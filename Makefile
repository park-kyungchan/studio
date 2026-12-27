.PHONY: test

test:
	@test -n "$(DATABASE_URL)" || (echo "DATABASE_URL is required for intake" >&2; exit 1)
	python3 ci/check_parts.py
	@set -e; for job in $$(python3 ci/check_parts.py --jobs); do \
		mods="$$(python3 ci/check_parts.py --job "$$job")"; \
		echo "=== $$job: $$mods ==="; \
		case "$$job" in \
			store_*) env -u DATABASE_URL python3 -m unittest $$mods -v ;; \
			*) python3 -m unittest $$mods -v ;; \
		esac; \
	done
