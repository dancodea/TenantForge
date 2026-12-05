UV := $(shell command -v uv 2>/dev/null || echo $(HOME)/.hermes/bin/uv)
ENV_FLAG := $(if $(wildcard .env),--env-file .env,)
COMPOSE := docker compose $(ENV_FLAG) -f docker/docker-compose.yml

.PHONY: up down migrate test lint format run worker logs

up:
	$(COMPOSE) up -d

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f

migrate:
	$(UV) run alembic upgrade head

test:
	$(UV) run pytest

lint:
	$(UV) run ruff check .
	$(UV) run ruff format --check .
	$(UV) run mypy app

format:
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

run:
	$(UV) run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

worker:
	$(UV) run arq app.workers.settings.WorkerSettings
