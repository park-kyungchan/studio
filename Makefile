.PHONY: test-core

test-core:
	@test -n "$(DATABASE_URL)" || (echo "DATABASE_URL is required" >&2; exit 1)
	psql "$(DATABASE_URL)" -v ON_ERROR_STOP=1 -f db/migrations/001_core.sql
	python3 tools/check_ontology.py ontology/studio.ontology.json
	psql "$(DATABASE_URL)" -v ON_ERROR_STOP=1 -f tests/core.sql
