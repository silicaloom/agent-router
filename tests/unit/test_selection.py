from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from agent_router import config, selection
from agent_router.logging import RequestLog


def make_config(tmp_path: Path, *names: str) -> config.Config:
    providers = {
        name: config.Provider(
            name=name,
            api_key=f"{name}-key",
            base_urls={"anthropic": f"https://{name}.example.com"},
            models={"claude-*": f"{name}-model"},
        )
        for name in names or ("first", "second")
    }
    return config.Config(
        path=tmp_path / "config.toml",
        host="127.0.0.1",
        port=8787,
        providers=providers,
        logging=config.LoggingConfig(
            level="info", path=tmp_path / "logs" / "agent-router.log"
        ),
        timeout_seconds=120.0,
        max_body_bytes=1024,
    )


def write_active(path: Path, text: str, tick: int) -> None:
    """Write ``text`` and force a distinct modification time for ``tick``."""
    path.write_text(text)
    os.utime(path, ns=(tick * 10**9, tick * 10**9))


@pytest.fixture
def setup(tmp_path: Path) -> tuple[config.Config, Path, RequestLog]:
    loaded = make_config(tmp_path)
    path = tmp_path / "active"
    return loaded, path, RequestLog(loaded.logging.path)


def warnings(log: RequestLog) -> list[dict[str, object]]:
    import json

    lines = [json.loads(line) for line in log.path.read_text().splitlines()]
    return [line for line in lines if line.get("level") == "warning"]


def test_write_stores_one_line_and_a_private_mode(setup) -> None:
    _, path, _ = setup

    selection.write(path, "second")

    assert selection.read(path) == "second"
    assert path.read_text() == "second\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_read_returns_empty_for_a_missing_file(tmp_path: Path) -> None:
    assert selection.read(tmp_path / "missing") == ""


def test_current_reports_the_active_provider(setup) -> None:
    loaded, path, log = setup
    selection.write(path, "second")

    selector = selection.Selector(loaded, path, log)

    assert selector.current() == "second"


def test_current_fails_at_startup_when_the_file_is_missing(setup) -> None:
    loaded, path, log = setup

    with pytest.raises(selection.SelectionError) as error:
        selection.Selector(loaded, path, log).current()

    message = str(error.value)
    assert str(path) in message
    assert "agent-router use" in message


def test_current_fails_at_startup_when_the_file_is_empty(setup) -> None:
    loaded, path, log = setup
    write_active(path, "\n", tick=1)

    with pytest.raises(selection.SelectionError) as error:
        selection.Selector(loaded, path, log).current()

    assert str(path) in str(error.value)


def test_current_fails_at_startup_for_an_unknown_name(setup) -> None:
    loaded, path, log = setup
    write_active(path, "typo\n", tick=1)

    with pytest.raises(selection.SelectionError) as error:
        selection.Selector(loaded, path, log).current()

    message = str(error.value)
    assert "typo" in message
    assert "first" in message
    assert "second" in message


def test_current_sees_a_changed_file(setup) -> None:
    loaded, path, log = setup
    selection.write(path, "first")
    selector = selection.Selector(loaded, path, log)
    assert selector.current() == "first"

    selection.write(path, "second")

    assert selector.current() == "second"


def test_current_keeps_the_last_provider_for_an_unknown_name(setup) -> None:
    loaded, path, log = setup
    selection.write(path, "first")
    selector = selection.Selector(loaded, path, log)
    selector.current()

    write_active(path, "typo\n", tick=100)

    assert selector.current() == "first"
    assert warnings(log)[-1]["active"] == "typo"
    assert warnings(log)[-1]["provider"] == "first"


def test_current_keeps_the_last_provider_when_the_file_disappears(setup) -> None:
    loaded, path, log = setup
    selection.write(path, "first")
    selector = selection.Selector(loaded, path, log)
    selector.current()

    path.unlink()

    assert selector.current() == "first"
    assert warnings(log)


def test_current_keeps_the_last_provider_for_an_empty_file(setup) -> None:
    loaded, path, log = setup
    selection.write(path, "first")
    selector = selection.Selector(loaded, path, log)
    selector.current()

    write_active(path, "", tick=100)

    assert selector.current() == "first"
    assert warnings(log)


def test_each_distinct_bad_value_warns_once(setup) -> None:
    loaded, path, log = setup
    selection.write(path, "first")
    selector = selection.Selector(loaded, path, log)
    selector.current()

    for tick, value in ((100, "typo\n"), (200, "typo\n"), (300, "other\n")):
        write_active(path, value, tick=tick)
        assert selector.current() == "first"

    assert [warning["active"] for warning in warnings(log)] == ["typo", "other"]


def test_a_good_value_clears_the_remembered_bad_values(setup) -> None:
    loaded, path, log = setup
    selection.write(path, "first")
    selector = selection.Selector(loaded, path, log)
    selector.current()

    for tick, value in ((100, "typo\n"), (200, "second\n"), (300, "typo\n")):
        write_active(path, value, tick=tick)
        selector.current()

    assert [warning["active"] for warning in warnings(log)] == ["typo", "typo"]
    assert selector.current() == "second"
