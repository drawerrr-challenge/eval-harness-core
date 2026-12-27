.PHONY: test docker-build docker-run-no-network install-dev

PYTHON ?= python3

install-dev:
	$(PYTHON) -m pip install -e ".[dev]"

test: install-dev
	$(PYTHON) -m pytest tests/ -q

docker-build:
	docker build -t drawerrr-eval-core .

docker-run-no-network: docker-build
	mkdir -p results
	docker run --rm --network none drawerrr-eval-core \
		python -m drawerrr_eval info