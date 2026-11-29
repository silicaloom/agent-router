from __future__ import annotations

import json
import socket
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from .conftest import (
    RouterHarness,
    free_port,
    start_mock_openai_upstream,
    start_mock_upstream,
)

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
    assert record["upstream_message"] == "upstream-error-body"
    assert record["protocol"] == "anthropic"
    assert record["provider"] == "mock"
    assert record["upstream_model"] == "upstream-model"
    assert record["stream"] is False
    assert "duration_ms" in record
    assert record["input_tokens"] is None
    assert record["output_tokens"] is None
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


def test_models_exact_wildcard_and_default_apply_the_upstream_model(
    router_factory: Callable[..., RouterHarness],
) -> None:
    routes = {
        "claude-sonnet-4-5": "exact-model",
        "claude-*": "wildcard-model",
        "default": "default-model",
    }
    router = router_factory(models=routes)

    for model in ("claude-sonnet-4-5", "claude-opus-4-6", "gpt-5"):
        response = post_message(router, {**REQUEST_BODY, "model": model})
        assert response.status_code == 200

    assert router.upstream is not None
    recorded_models = [
        request.body["model"] for request in router.upstream.recorder.requests
    ]
    assert recorded_models == ["exact-model", "wildcard-model", "default-model"]


def test_a_model_miss_is_a_400_listing_the_patterns(
    router_factory: Callable[..., RouterHarness],
) -> None:
    router = router_factory(models={"claude-*": "wildcard-model"})

    response = post_message(router, {**REQUEST_BODY, "model": "gpt-5"})

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert "claude-*" in response.json()["error"]["message"]
    assert router.upstream is not None
    assert not router.upstream.recorder.requests


PROTOCOLS = pytest.mark.parametrize("protocol", ["anthropic", "openai"])


def error_router(
    router_factory: Callable[..., RouterHarness],
    protocol: str,
    *,
    status: int,
    error_body: dict[str, Any] | None = None,
    error_content: str | None = None,
) -> RouterHarness:
    """A router whose only provider speaks ``protocol`` and fails with ``status``."""
    start = (
        start_mock_upstream if protocol == "anthropic" else start_mock_openai_upstream
    )
    upstream = start(status=status, error_body=error_body, error_content=error_content)
    if protocol == "anthropic":
        return router_factory(upstream=upstream)
    return router_factory(upstream=upstream, openai_base_url=upstream.base_url)


@PROTOCOLS
def test_an_upstream_error_message_reaches_the_response_and_the_log(
    router_factory: Callable[..., RouterHarness], protocol: str
) -> None:
    error_body = {
        "error": {
            "message": "quota exceeded for org 42",
            "type": "insufficient_quota",
        },
        "request_id": "body-only-marker",
    }
    router = error_router(router_factory, protocol, status=429, error_body=error_body)

    response = post_message(router, REQUEST_BODY)

    assert response.status_code == 429
    assert response.json()["error"]["type"] == "rate_limit_error"
    message = response.json()["error"]["message"]
    assert "mock" in message
    assert "429" in message
    assert "quota exceeded for org 42" in message
    assert "insufficient_quota" not in message
    assert "body-only-marker" not in message

    contents = router.log_path.read_text()
    [record] = [json.loads(line) for line in contents.splitlines()]
    assert record["protocol"] == protocol
    assert record["error"] == "rate_limit_error"
    assert record["upstream_message"] == "quota exceeded for org 42"
    assert "insufficient_quota" not in contents
    assert "body-only-marker" not in contents


@PROTOCOLS
def test_a_credential_in_the_upstream_message_is_redacted_in_both_places(
    router_factory: Callable[..., RouterHarness], protocol: str
) -> None:
    # EXAMPLE marks this as a placeholder for the repository secret scan.
    secret = "sk-ant-api03-EXAMPLEredaction"
    router = error_router(
        router_factory,
        protocol,
        status=401,
        error_body={"error": {"message": f"invalid api key {secret}"}},
    )

    response = post_message(router, REQUEST_BODY)

    assert response.status_code == 401
    assert response.json()["error"]["type"] == "authentication_error"
    message = response.json()["error"]["message"]
    assert "[REDACTED]" in message
    assert "EXAMPLEredaction" not in message

    contents = router.log_path.read_text()
    [record] = [json.loads(line) for line in contents.splitlines()]
    assert record["upstream_message"] == "invalid api key [REDACTED]"
    assert "EXAMPLEredaction" not in contents


@PROTOCOLS
def test_the_response_and_the_log_show_the_same_redacted_message(
    router_factory: Callable[..., RouterHarness], protocol: str
) -> None:
    # The header form is redacted by the service before it builds the message
    # and the whole message is redacted again by error_response; the log field
    # must still equal what the client sees. EXAMPLE marks the placeholder for
    # the repository secret scan.
    secret = "sk-ant-api03-EXAMPLEtwice"
    router = error_router(
        router_factory,
        protocol,
        status=401,
        error_body={"error": {"message": f"bad key Authorization: Bearer {secret}"}},
    )

    response = post_message(router, REQUEST_BODY)

    message = response.json()["error"]["message"]
    assert "[REDACTED]" in message
    assert "EXAMPLEtwice" not in message

    contents = router.log_path.read_text()
    [record] = [json.loads(line) for line in contents.splitlines()]
    assert record["upstream_message"] == "bad key Authorization: [REDACTED]"
    assert message.endswith(f": {record['upstream_message']}")
    assert "EXAMPLEtwice" not in contents


@pytest.mark.parametrize(
    ("error_body", "error_content"),
    [
        (None, "<html>bad gateway</html>"),
        ({"error": {"type": "server_error"}}, None),
    ],
)
@PROTOCOLS
def test_a_body_without_a_string_message_keeps_the_generic_message(
    router_factory: Callable[..., RouterHarness],
    protocol: str,
    error_body: dict[str, Any] | None,
    error_content: str | None,
) -> None:
    router = error_router(
        router_factory,
        protocol,
        status=503,
        error_body=error_body,
        error_content=error_content,
    )

    response = post_message(router, REQUEST_BODY)

    assert response.status_code == 503
    assert response.json()["error"]["type"] == "api_error"
    assert (
        response.json()["error"]["message"]
        == "upstream provider mock returned status 503"
    )
    assert "bad gateway" not in response.text

    contents = router.log_path.read_text()
    [record] = [json.loads(line) for line in contents.splitlines()]
    assert record["upstream_message"] is None
    assert "bad gateway" not in contents


@PROTOCOLS
def test_a_long_upstream_message_is_truncated_to_500_after_redaction(
    router_factory: Callable[..., RouterHarness], protocol: str
) -> None:
    router = error_router(
        router_factory,
        protocol,
        status=403,
        error_body={"error": {"message": "z" * 600}},
    )

    response = post_message(router, REQUEST_BODY)

    assert response.status_code == 403
    assert response.json()["error"]["type"] == "permission_error"
    message = response.json()["error"]["message"]
    assert message.startswith("upstream provider mock returned status 403: ")
    assert message.endswith("z" * 500)
    assert "z" * 501 not in message

    contents = router.log_path.read_text()
    [record] = [json.loads(line) for line in contents.splitlines()]
    assert record["upstream_message"] == "z" * 500
    assert "z" * 501 not in contents
