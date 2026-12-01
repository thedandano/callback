.PHONY: install build check test-unit test-integration test-remote fmt lint type imports clean

BUILD_VERSION ?= $(shell scripts/build-version.sh)

ifdef INSTALL_DIR
INSTALL_PREFIX := UV_TOOL_BIN_DIR=$(INSTALL_DIR)
endif

install:
	@printf 'Build version: %s\n' '$(BUILD_VERSION)'
	rm -rf build
	CALLBACK_BUILD_VERSION="$(BUILD_VERSION)" $(INSTALL_PREFIX) uv tool install \
		--force --reinstall-package callback --refresh-package callback .
	@command -v callback >/dev/null 2>&1 && command -v callback || true

build:
	@printf 'Build version: %s\n' '$(BUILD_VERSION)'
	CALLBACK_BUILD_VERSION="$(BUILD_VERSION)" uv build

check: fmt lint imports type test-unit

test-unit:
	uv run pytest tests/ -m "not integration"

test-integration:
	uv run pytest tests/ -m integration

test-remote:
	docker compose -f docker/storage.yml up -d --wait
	uv run pytest -m integration

fmt:
	uv run ruff format .

lint:
	uv run ruff check .

type:
	uv run pyright

imports:
	uv run lint-imports

clean:
	rm -rf build dist .ruff_cache
	find . -type d -name __pycache__ -prune -exec rm -rf '{}' +
