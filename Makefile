# Entry points for the local (no-Docker) profile and the compose profile.
#
# The local profile needs only Python: no Docker, no JVM, no Node, no mongod.
#   make setup && make dev      then, in another terminal:  make demo

SHELL := /bin/sh
VENV  := .venv
ifeq ($(OS),Windows_NT)
  PY := $(VENV)/Scripts/python.exe
else
  PY := $(VENV)/bin/python
endif

SYMBOLS ?= AAPL,MSFT,NVDA,GOOGL,AMZN
SPEED   ?= 400
DRIFT   ?= AAPL

.PHONY: help setup preflight seed dev demo verify test lint clean up down dev-logs

help:
	@echo "  make setup      create venv, install deps, seed data, write .env"
	@echo "  make preflight  report every dependency and the adapters it selects"
	@echo "  make dev        run bus + pipeline + API :8000 + dashboard :3000"
	@echo "  make demo       scripted end-to-end run against a live 'make dev'"
	@echo "  make verify     tests + bus contract suite + import-boundary check"
	@echo "  make bench      run every benchmark, write benchmarks/results.md"
	@echo "  make bench-full same, with more repeats and all symbols"
	@echo "  make seed       fetch OHLCV history and ingest filings/news"
	@echo "  make up/down    full Docker compose profile (optional)"

$(VENV):
	python -m venv $(VENV)

setup: $(VENV)
	$(PY) -m pip install --upgrade pip
	$(PY) -m pip install -r requirements-dev.txt
	@test -f .env || cp .env.example .env
	@echo ""
	@echo "  Now: make seed    (downloads market data)"
	@echo "  Then: make dev"

preflight:
	$(PY) scripts/preflight.py

seed:
	$(PY) -m services.ingest.fetch_history --symbols $(SYMBOLS) --interval 5m --period 5d
	-$(PY) -m services.ingest.documents --symbols $(SYMBOLS) --limit 8
	$(PY) -m services.selector.run

dev:
	$(PY) scripts/dev.py

demo:
	$(PY) scripts/demo.py --symbols $(SYMBOLS) --speed $(SPEED) --drift-symbol $(DRIFT)

dev-logs:
	@tail -f logs/$(filter-out $@,$(MAKECMDGOALS)).log

bench:
	$(PY) -m benchmarks.run

bench-full:
	$(PY) -m benchmarks.run --full

test:
	$(PY) -m pytest tests/ -q

lint:
	-$(PY) -m ruff check services packages tests

verify: lint
	$(PY) -m pytest tests/ -q
	$(PY) scripts/check_boundaries.py

clean:
	rm -rf data/bus data/store out logs
	@echo "  cleared bus, store, reports and logs (replay CSVs kept)"

up:
	docker compose up --build -d

down:
	docker compose down
