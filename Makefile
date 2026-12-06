.PHONY: install backend frontend

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

test-migration:
	cd backend && .venv/bin/python /workspace/tests/test_migration_core.py

scenario:
	cd backend && .venv/bin/python /workspace/scripts/run_migration_scenario.py

scenario-keep:
	cd backend && .venv/bin/python /workspace/scripts/run_migration_scenario.py --keep
