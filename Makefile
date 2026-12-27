.PHONY: test

test:
	@test -n "$(DATABASE_URL)" || (echo "DATABASE_URL is required for intake" >&2; exit 1)
	python3 ci/check_parts.py
	python3 -m unittest $$(python3 ci/check_parts.py --job checks) -v
	python3 -m unittest $$(python3 ci/check_parts.py --job intake) -v
	env -u DATABASE_URL python3 -m unittest $$(python3 ci/check_parts.py --job store_a) -v
	env -u DATABASE_URL python3 -m unittest $$(python3 ci/check_parts.py --job store_b) -v
	env -u DATABASE_URL python3 -m unittest $$(python3 ci/check_parts.py --job store_install) -v
	env -u DATABASE_URL python3 -m unittest $$(python3 ci/check_parts.py --job store_first_load) -v
	env -u DATABASE_URL python3 -m unittest $$(python3 ci/check_parts.py --job store_said_done) -v
	env -u DATABASE_URL python3 -m unittest $$(python3 ci/check_parts.py --job store_load) -v
	ci/web
