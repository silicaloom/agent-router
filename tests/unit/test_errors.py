from __future__ import annotations

import json

import pytest

from agent_router import errors


def test_error_response_is_the_anthropic_envelope() -> None:
    response = errors.error_response(401, "authentication_error", "missing token")

    assert response.status_code == 401
    assert json.loads(response.body) == {
        "type": "error",
        "error": {"type": "authentication_error", "message": "missing token"},
    }


def test_error_response_redacts_the_message() -> None:
    response = errors.error_response(
        502,
        "api_error",
        "Bearer " + "abc123",
    )

    message = json.loads(response.body)["error"]["message"]
    assert "abc123" not in message
    assert "[REDACTED]" in message


@pytest.mark.parametrize("message", [42, None, "", " \n\t"])
def test_upstream_message_is_none_when_the_message_is_unusable(
    message: object,
) -> None:
    assert errors.upstream_message({"error": {"message": message}}) is None


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (400, "invalid_request_error"),
        (401, "authentication_error"),
        (403, "permission_error"),
        (404, "not_found_error"),
        (429, "rate_limit_error"),
        (500, "api_error"),
        (502, "api_error"),
        (503, "api_error"),
        (504, "api_error"),
    ],
)
def test_map_upstream_preserves_status_classification(
    status: int, error_type: str
) -> None:
    assert errors.map_upstream(status) == error_type
