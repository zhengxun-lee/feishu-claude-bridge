.PHONY: run test check clean
PYTHON ?= .venv/bin/python

run:
	@./scripts/feishu serve

test:
	$(PYTHON) -m pytest -q

check:
	$(PYTHON) -m ruff check bridge_v2 experiments tests
	$(PYTHON) -m ruff format --check bridge_v2 experiments tests
	$(MAKE) test

# Never traverse virtual environments, live sessions or user configuration.
clean:
	@for dir in __pycache__ .pytest_cache .ruff_cache .mypy_cache \
		bridge_v2/__pycache__ experiments/__pycache__ tests/__pycache__; do \
		if [ -d "$$dir" ] && [ ! -L "$$dir" ]; then \
			find "$$dir" -depth -delete || exit 1; \
		fi; \
	done
