SHELL := /bin/sh
# Prefer the pinned 0.0.19 toolchain when present; 0.0.29+ currently rejects
# vendor/batatui's root std.sys.Host provide (see README Known boundaries).
BLOOD ?= $(shell if [ -x "$(HOME)/.blood/toolchains/v0.0.19/blood" ]; then echo "$(HOME)/.blood/toolchains/v0.0.19/blood"; else echo "$(HOME)/.blood/bin/blood"; fi)
BLOOD_PATH := PATH="$(HOME)/.blood/bin:$$PATH"

.PHONY: all build check test lint verify refresh snapshot screenshots interactive interactive-offline live-check install doctor herdr-pin hc-pin source-host dist clean

all: build

build:
	@mkdir -p bin
	$(BLOOD_PATH) $(BLOOD) build kaiusage.main -o ./bin/kaiusage --release

check:
	$(BLOOD_PATH) $(BLOOD) check

test:
	$(BLOOD_PATH) $(BLOOD) test

lint:
	$(BLOOD_PATH) $(BLOOD) lint

verify: check test build
	python3 tests/cli_test.py
	python3 tests/test_connection.py
	python3 tests/test_history.py
	python3 tests/test_local_aiusage.py
	python3 tests/test_local_pricing.py
	python3 tests/test_portable.py
	python3 tests/test_release_packaging.py
	python3 tests/interactive_test.py --offline
	python3 tests/interactive_test.py

live-check:
	python3 scripts/live_snapshot.py --fixture data | python3 -c 'import json,sys; d=json.load(sys.stdin); print("fixture ok:", d["source_host"], list(d["periods"]))'
	./kaiusage doctor

# Pull a fresh snapshot from the configured tracker into data/ and app/src/snapshot.blood, then rebuild.
refresh:
	python3 tools/refresh_snapshot.py
	$(MAKE) build

snapshot:
	python3 tools/refresh_snapshot.py --fixture data

screenshots: build
	python3 tools/screenshots.py

install: build
	./install.sh $(INSTALL_ARGS)

doctor: build
	./kaiusage doctor

herdr-pin:
	@if command -v hc >/dev/null 2>&1; then python3 integrations/herdr/ensure_hc_pane.py --verbose; else python3 integrations/herdr/ensure_pane.py --focus --verbose; fi

hc-pin:
	python3 integrations/herdr/ensure_hc_pane.py --verbose

source-host:
	scripts/install-source-host.sh $(SOURCE_HOST_ARGS)

dist: build
	python3 tools/make_dist.py $(DIST_ARGS)

interactive: build
	./kaiusage

interactive-offline: build
	./kaiusage --offline

clean:
	rm -rf bin .blood
