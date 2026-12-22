# studio

Core PostgreSQL 17 operational model for a small service business: typed database actions, row-level security, epistemic claims, append-only action log, and outbox.

## Test

```sh
DATABASE_URL=postgres://postgres:postgres@localhost:5432/postgres make test-core
```

See [docs/MODEL.md](docs/MODEL.md) and [docs/SECURITY.md](docs/SECURITY.md).
