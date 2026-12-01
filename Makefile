.DEFAULT_GOAL := help
PYTHON ?= python3
BUNDLE ?= dist/eu.webeid.WebEid.flatpak
.PHONY: help build test install uninstall doctor

help:
	@printf '%s\n' 'Targets: build test install uninstall doctor' \
	  'For command-line options, invoke the corresponding script directly.'

build:
	./scripts/build.sh

test:
	$(PYTHON) -m unittest discover -s tests -p 'test*.py' -v

install:
	./scripts/install.sh --user --bundle "$(BUNDLE)"

uninstall:
	./scripts/uninstall.sh

doctor:
	./scripts/doctor.sh
