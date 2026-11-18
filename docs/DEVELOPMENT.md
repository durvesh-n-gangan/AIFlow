# Development guide

Conventions every change should follow. The hardening roadmap lives in
[`plans/aiflow-architecture-blueprint.md`](../plans/aiflow-architecture-blueprint.md).

## Setup

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
```

## The gate (run before every commit)

```bash
.venv/bin/python -m pytest -q --cov
.venv/bin/ruff check .
.venv/bin/lint-imports
.venv/bin/python manage.py makemigrations --check --dry-run
```

`pytest` forces an isolated environment (see `[tool.pytest.ini_options].env` in
`pyproject.toml`): eager tasks, a throwaway SQLite test database, a test
secret key, and the in-memory email backend. A `stub` provider is registered
for every test (`conftest.py`), so tests never call a real AI API.

## Layout and layering

| Layer | Where | Rule |
|---|---|---|
| Routing | `*/urls.py` | URL → view only |
| HTTP adapters | `*/views.py` (DRF) | Parse/authorise/serialise; no domain logic |
| Domain services | `*/services.py`, `pipelines/validation.py`, `execution/engine.py` | Business rules, state transitions |
| Data | `*/models.py` | Django ORM only; every queryset is scoped to `request.user` |
| Pure helpers | `core/` | Must not import Django or any app (enforced by import-linter) |
| Block plug-ins | `blocks/` | Never import models or the engine; use the injected `Services` |

## Errors

- `BlockError` — user-facing block failure; becomes `RunStep.error`.
- `PauseExecution(kind, payload)` — suspends a run (`approval` / `budget`).
- `ProviderError` — provider/network failure inside a connector.
- Views answer with DRF's `{"detail": "..."}` shape.
- Never put tracebacks or secrets into `Run.error` (it is returned to API callers).

## Tests

| Folder | What |
|---|---|
| `tests/unit/` | pure functions, blocks with a fake `Services`, serializers |
| `tests/integration/` | engine runs end to end, API endpoints, budgets, KB |
| `tests/security/` | SSRF, path traversal, authorisation matrix, throttling, sandbox |
| `tests/e2e/` | Playwright journeys (`pytest -m e2e`, needs `playwright install chromium`) |

Build graphs with `tests/factories.py` helpers (`input_node`, `output_node`,
`node`, `edge`, `build_workflow`, `run_sync`) — they use the real port keys.

## Migrations

Migrations are committed. Never generate them at deploy time. CI fails if
`makemigrations --check` finds model changes without a migration.

## Running the suite on PostgreSQL

The suite ignores `DATABASE_URL` (pytest-env blanks it). Point it at a
throwaway Postgres database with `AIFLOW_TEST_DATABASE_URL` instead:

```bash
pip install -r requirements-postgres.txt
AIFLOW_TEST_DATABASE_URL=postgres://aiflow:aiflow@localhost:5432/aiflow .venv/bin/python -m pytest -q
```

pytest-django creates and drops a `test_`-prefixed database, so the role needs
`CREATEDB`. CI runs this against `postgres:16`.
