from __future__ import annotations

import json
import os
import secrets
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from agent_router import auth

from .conftest import free_port, start_mock_upstream, write_config, write_private

REQUEST_BODY = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 16,
    "system": "secret instructions",
    "messages": [{"role": "user", "content": "hello"}],
}


def wait_for_health(base_url: str, process: subprocess.Popen[str]) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError("server exited before becoming healthy")
        try:
            if httpx.get(f"{base_url}/health", timeout=0.5).status_code == 200:
                return
        except httpx.HTTPError:
            time.sleep(0.05)
    raise AssertionError("server did not become healthy")


@pytest.mark.parametrize("stop_signal", [signal.SIGTERM, signal.SIGINT])
def test_signal_stops_the_server_flushes_logs_and_exits_zero(
    tmp_path: Path, stop_signal: signal.Signals
) -> None:
    api_key = "provider-" + secrets.token_urlsafe(16)
    upstream = start_mock_upstream()
    home = tmp_path / "home"
    root = home / ".agent-router"
    root.mkdir(parents=True)
    root.chmod(0o700)
    port = free_port()
    log_path = root / "logs" / "agent-router.log"
    config_path = write_config(
        root / "config.toml",
        port=port,
        anthropic_base_url=upstream.base_url,
        api_key=api_key,
        log_path=log_path,
    )
    token = auth.generate_token()
    write_private(root / "token", f"{token}\n")

    environment = {**os.environ, "HOME": str(home)}
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "agent_router",
            "serve",
            "--config",
            str(config_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        wait_for_health(base_url, process)
        response = httpx.post(
            f"{base_url}/v1/messages",
            headers={"authorization": f"Bearer {token}"},
            json=REQUEST_BODY,
        )
        assert response.status_code == 200
        process.send_signal(stop_signal)
        returncode = process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        upstream.stop()

    stdout, stderr = process.communicate()
    assert returncode == 0
    assert f"ANTHROPIC_BASE_URL={base_url}" in stdout
    assert f"ANTHROPIC_AUTH_TOKEN={token}" in stdout
    assert "active provider: mock" in stdout
    assert str(config_path) in stdout
    assert str(log_path) in stdout
    assert api_key not in stdout
    assert api_key not in stderr
    assert token not in stderr

    records = [json.loads(line) for line in log_path.read_text().splitlines()]
    events = [record.get("event") for record in records]
    assert "startup" in events
    assert "shutdown" in events
    startup = next(record for record in records if record.get("event") == "startup")
    assert startup["active"] == "mock"
    request_records = [record for record in records if "request_id" in record]
    message_records = [
        record for record in request_records if record["provider"] == "mock"
    ]
    assert len(message_records) == 1
    assert message_records[0]["status"] == 200
    assert message_records[0]["protocol"] == "anthropic"
    health_records = [record for record in request_records if record["model"] is None]
    assert len(health_records) == 1
    assert health_records[0]["status"] == 200

    contents = log_path.read_text()
    assert api_key not in contents
    assert token not in contents
    assert "secret instructions" not in contents
    assert "hello" not in contents
    assert stat.S_IMODE(log_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(log_path.parent.stat().st_mode) == 0o700
    assert upstream.recorder.requests[0].body["model"] == "upstream-model"
