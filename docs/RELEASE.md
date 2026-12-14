# Releasing

## 1. Automated checks

```bash
scripts/release_check.sh
```

Runs lint, layering, migrations, the API schema, all tests with coverage, the
browser journeys, the production settings check and a dependency audit. It needs
a clean working tree and `playwright install chromium`.

## 2. Checks that need something this machine may not have

Tick these for every release; leave a box open rather than assume.

- [ ] CI is green on the release commit: SQLite, PostgreSQL, browser journeys, Docker image.
- [ ] A fresh Ubuntu server set up with `deploy/setup_vps.sh` serves the site over HTTPS.
- [ ] On that server a signed-out request for an uploaded file is refused, its owner
      can download it, and `/protected-media/…` answers 404 from outside.
- [ ] `docker compose up -d --build` over the previous version's volume keeps the data
      and serves the new CSS and JavaScript.
- [ ] One pipeline has run against a real model provider.

## 3. Upgrade rehearsal

Apply the new migrations to a **copy** of a real database before touching the original:

```bash
mkdir -p /tmp/aiflow-upgrade && cp data/db.sqlite3 /tmp/aiflow-upgrade/
AIFLOW_E2E_DIR=/tmp/aiflow-upgrade DJANGO_SETTINGS_MODULE=tests.e2e.settings python manage.py migrate
```

Stop the app before copying (or use `sqlite3 data/db.sqlite3 ".backup copy.sqlite3"`),
because recent writes may still be in the `-wal` file next to the database.

## 4. Publish

- [ ] Decide what happens to `plans/`: it describes the vulnerabilities 1.0 fixes in
      detail. Don't publish it while installs without the fixes are still running.
- [ ] `VERSION` in `SPECTACULAR_SETTINGS` (`config/settings.py`) matches the tag.
- [ ] Merge to `main`, tag `vX.Y.Z`, push both.

## Upgrading to 1.0

Back up `data/` and `.env` first. Then, before restarting:

- **The app refuses to start with `DEBUG=false`** and the development `SECRET_KEY`, no
  `CREDENTIAL_ENCRYPTION_KEY`, `TASKS_EAGER=true`, or signup and the Code block both on.
  If credentials were stored without an encryption key, set it to the current `SECRET_KEY`.
- **Signup and the Code block are off** with `DEBUG=false` unless `.env` turns one on.
- **Private addresses are blocked** with `DEBUG=false`. For Ollama or another service on
  your network, set `ALLOW_PRIVATE_NETWORK=true`.
- **“Custom API” credentials** must list their allowed hosts: edit and save each one.
- **nginx** (VPS): replace the `location /media/` block in
  `/etc/nginx/sites-available/aiflow` with the `/protected-media/` one from
  `deploy/nginx.conf`, add `X_ACCEL_PREFIX=/protected-media/` to `.env`, then
  `nginx -t && systemctl reload nginx`. Until then uploads stay public.
- **API callers that send files** pass the object returned by the upload (it has an
  `id`); a `path` is no longer accepted. Files uploaded before 1.0 can't be reused.
- **`GET /api/runs/`** returns pages: `{next, previous, results}` instead of a list.
