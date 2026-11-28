.PHONY: check e2e

check:
	uv sync --frozen
	uv run ruff format --check .
	uv run ruff check .
	uv run mypy src
	uv run coverage run --source=agent_router -m pytest tests/unit
	uv run coverage report --fail-under=85
	uv run python scripts/check_secrets.py
	python3 scripts/check-docs.py

e2e:
	uv run pytest tests/e2e
