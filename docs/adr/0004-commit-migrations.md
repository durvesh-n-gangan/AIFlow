# ADR-004: Commit migrations; never generate them at deploy time

- **Status:** Accepted
- **Date:** 2026-11-18

## Context

The deploy scripts (`deploy/docker-entrypoint.sh`, `deploy/setup_vps.sh`,
`deploy/update.sh`) ran `makemigrations` before `migrate` on every boot or
update, and the README told users to do the same. That has three problems:

- A server could invent a migration nobody reviewed, with a different name
  from the one a later release ships, which breaks the next `migrate`.
- Data migrations (for example the de-duplication that has to run before a
  unique constraint is added) can't be generated; they must be written and
  shipped.
- The schema of a running instance was not reproducible from the repository.

## Decision

- Every model change ships with its migration in the same commit.
- CI runs `python manage.py makemigrations --check --dry-run` and fails if a
  model change has no migration.
- Deploy scripts and docs run only `migrate`; `makemigrations` is never run on a
  server.
- A data migration that must precede a schema change lives in its own migration
  file, with a no-op reverse, so the schema change can be applied and reversed
  separately (Postgres can reject mixing row changes and `ALTER TABLE` in one
  transaction).
- Migrations are checked to apply from zero to latest and back to zero.

## Alternatives considered

- **Generate at boot (the old behaviour).** Rejected for the reasons above.
- **Squash everything into one initial migration per release.** Breaks upgrades
  of existing instances.

## Consequences

- Contributors must run `makemigrations` locally and commit the result; CI
  catches anything missed.
- Existing instances that generated their own `0002_*` files locally need those
  untracked files removed before updating (`git status` on the server shows them).
