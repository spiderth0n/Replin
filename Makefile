.PHONY: help install test lint demo clean
.DEFAULT_GOAL := help

PY ?= python3
VENV ?= .venv
BIN := $(VENV)/bin
EXAMPLE := examples/voice-coach-mcp
SAMPLE := $(EXAMPLE)/sample-manifest.json
DEMO_OUT ?= demo-out

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-10s %s\n", $$1, $$2}'

install: ## Create .venv and install Replin with dev extras (editable)
	$(PY) -m venv $(VENV)
	$(BIN)/pip install --upgrade pip
	$(BIN)/pip install -e '.[dev]'

test: install ## Run the test suite
	$(BIN)/pytest -q

lint: install ## Run ruff
	$(BIN)/ruff check src tests

demo: install ## Build the voice-coach sample for android, ios, claude_desktop, generic_mcp (+ grok) into demo-out/
	@for t in android_shell ios_shell claude_desktop generic_mcp grok; do \
		$(BIN)/replin convert $(SAMPLE) --target $$t --out $(DEMO_OUT) || exit 1; \
	done
	@echo "--- offline payload build (python mode, no dependencies to download) ---"
	$(BIN)/replin build $(SAMPLE) android_shell --project $(EXAMPLE) --out $(DEMO_OUT)/with-payload
	@echo "--- auto mode: detect this machine, resolve the example repo, package it ---"
	$(BIN)/replin detect
	$(BIN)/replin convert $(EXAMPLE) --out $(DEMO_OUT)/auto
	@echo "Demo plugins written to $(DEMO_OUT)/"

clean: ## Remove build and demo output
	rm -rf $(DEMO_OUT) dist build *.egg-info src/*.egg-info .pytest_cache .ruff_cache
