.PHONY: install test lint type eval up
install:; uv sync
test:; uv run pytest -q
lint:; uv run ruff check .
type:; uv run mypy invoiceiq
eval:; uv run invoiceiq eval --n 120 --seed 7
up:; docker compose up --build
