.PHONY: up down build logs token test

up:
	docker compose up -d --build

down:
	docker compose down

build:
	docker compose build

logs:
	docker compose logs -f graphiti

token:
	docker logs graphiti 2>&1 | grep "SETUP TOKEN" | tail -1

test:
	docker run --rm -v $(PWD)/backend/adapter:/app -w /app graphiti-memory:latest sh -c "pip install -q pytest pytest-asyncio && python -m pytest -q"
