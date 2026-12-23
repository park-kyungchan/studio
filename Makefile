.PHONY: test

test:
	@test -n "$(DATABASE_URL)" || (echo "DATABASE_URL is required" >&2; exit 1)
	python3 -m unittest discover -s tests -v
