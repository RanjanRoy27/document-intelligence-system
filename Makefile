# Aliases only. On Windows without make, run the python/docker commands directly (see AGENTS.md).
.PHONY: check-contracts check-contracts-strict test up down
check-contracts:
	python scripts/check_contracts.py
check-contracts-strict:
	python scripts/check_contracts.py --strict
test:
	pytest -q
up:
	docker compose up --build
down:
	docker compose down
