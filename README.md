# AIFlow

<a href="https://durvesh-n-gangan.github.io/durvesh-n-gangan/#repo=AIFlow"><img src="https://durvesh-n-gangan.github.io/durvesh-n-gangan/assets/gitworld/cards/AIFlow.svg" alt="AIFlow's building in my GitHub city, with a window for each day of commits" width="420"></a>

A self-hosted, low-code platform for building AI pipelines. Drag blocks onto a
canvas, wire them together, run them — in the browser, as an authenticated
JSON API, from a webhook, or on a cron schedule. Bring your own API keys for
any provider and mix models freely inside one pipeline (route cheap calls to
Groq/Gemini Flash, hard ones to Claude/GPT-4o, private ones to local Ollama).

Built with Django + DRF, vanilla JS (no build step, no CDN), SQLite, and Huey
for background work. One `pip install`, two commands, running.

## Features

- **Visual editor** — pan/zoom canvas, typed ports with wire-compatibility
  checks, live node status during runs, versions with one-click restore,
  import/export as JSON.
- **19 built-in blocks** — LLM, prompt template, model compare, image
  generation, ReAct agent with tools, multi-agent (sequential / supervisor /
  debate), router (expression or LLM-classified), loop over sub-pipelines,
  merge, sub-workflow, human approval, HTTP request, sandboxed-ish code,
  RAG search, conversation memory, notify (email/webhook), file→text,
  input/output. New blocks are ~40 lines of Python; the editor renders their
  config panel from the schema automatically.
- **BYOK, encrypted** — credentials per user, Fernet-encrypted at rest, scoped
  per block so a single pipeline can span providers. Built-in connectors:
  OpenAI, Anthropic, Google Gemini, Groq, Mistral, OpenRouter, Together,
  HuggingFace Inference, Ollama, any OpenAI-compatible server, and a generic
  authenticated HTTP API.
- **RAG** — knowledge bases with file/URL/text ingestion (PDF, DOCX, MD, TXT,
  CSV, JSON, HTML), chunking, embeddings via provider API or an offline
  built-in embedder, cosine search exposed both as a block and as agent tool.
- **Agents** — JSON-ReAct loop with calculator / HTTP GET / KB search / clock
  tools plus custom HTTP tools; multi-agent patterns with per-agent
  credential+model overrides.
- **Human-in-the-loop** — approval blocks pause the run; review, optionally
  edit the value, approve or reject from the run page.
- **Deployment modes** — interactive run form, `POST /api/run/<uuid>/` with
  per-pipeline API keys (`?sync=1` to wait for the result), public webhook
  URLs, and 5-field cron schedules.
- **Usage & cost tracking** — every provider call recorded; dashboard with
  per-day/provider/model/pipeline rollups; monthly budget caps that pause runs
  at the limit instead of silently spending (approve to continue).

## Quickstart

Requires Python 3.11+.

```bash
pip install -r requirements.txt
cp .env.example .env       # set SECRET_KEY + CREDENTIAL_ENCRYPTION_KEY (see file)

python manage.py migrate
python manage.py createsuperuser
python manage.py seed_templates    # optional: install the 4 starter templates

python manage.py runserver
```

Open http://127.0.0.1:8000/, sign in, add a credential under **Credentials**,
then create a pipeline (or instantiate a template and wire your key in).

> Migrations ship with the code and are applied with `migrate`; never run
> `makemigrations` on a server (see `docs/adr/0004-commit-migrations.md`).

### Background worker (optional)

By default `TASKS_EAGER=true`: runs and document ingestion execute inline in
the request — fine for a personal instance. For real background execution and
**for schedules to fire**, set `TASKS_EAGER=false` in `.env` and run a worker
alongside the web server:

```bash
python manage.py run_huey
```

## Deploy to a VPS (make it a real website)

Everything for a classic Ubuntu VPS (Hostinger, DigitalOcean, Hetzner, EC2…)
ships in `deploy/`. Rent the cheapest Ubuntu 22.04/24.04 box, point a DNS
**A record** (`flow.example.com → your VPS IP`), then on the server:

```bash
git clone <your-repo> /opt/aiflow        # or: scp aiflow.zip and unzip to /opt/aiflow
cd /opt/aiflow
sudo bash deploy/setup_vps.sh flow.example.com
```

One script, four prompts max. It installs nginx + certbot, creates a locked-down
`aiflow` system user and virtualenv, generates `.env` with fresh secrets
(`DEBUG=false`, signups **off**, `TASKS_EAGER=false`), runs migrations and
`collectstatic`, asks you to create the admin user, installs two systemd
services — `aiflow` (gunicorn web) and `aiflow-worker` (pipelines + cron
schedules) — wires the nginx site, and gets a Let's Encrypt certificate with
auto-renewal. Result: `https://flow.example.com`, surviving reboots.

Day-2 operations:

```bash
sudo journalctl -u aiflow -f             # web logs
sudo journalctl -u aiflow-worker -f      # run/schedule logs
sudo bash deploy/update.sh               # ship a new version (pull→migrate→restart)
```

The script header documents exactly what it touches and how to undo each
piece; re-running it is safe.

### Docker alternative (Coolify / Dokploy / CapRover / plain compose)

If your VPS runs a deploy panel instead, point it at the repo — the
`Dockerfile` is self-contained (gunicorn + whitenoise serve static files, no
nginx needed) — or use compose directly:

```bash
cp .env.example .env    # set secrets, DEBUG=false, TASKS_EAGER=false,
                        # BEHIND_PROXY=true, ALLOWED_HOSTS + CSRF_TRUSTED_ORIGINS
docker compose up -d --build
```

That starts a `web` container on :8000 and a `worker` container sharing one
data volume. Put your panel's proxy (or any reverse proxy) in front for the
domain + HTTPS. Note both containers write to the same SQLite files — fine at
personal scale; set `DATABASE_URL` to Postgres if you ever push it harder
(`pip install -r requirements-postgres.txt` adds the driver).

## Deploying a pipeline as an API

Create a key in the editor (**Deploy → API**), then:

```bash
# discover the input/output schema
curl -H "X-API-Key: pk_…" https://your-host/api/run/<workflow-uuid>/

# OpenAPI 3.1 document for this pipeline, for client generators
curl -H "X-API-Key: pk_…" https://your-host/api/run/<workflow-uuid>/openapi.json

# run and wait for the result (up to SYNC_RUN_TIMEOUT seconds)
curl -X POST "https://your-host/api/run/<workflow-uuid>/?sync=1" \
  -H "X-API-Key: pk_…" -H "Content-Type: application/json" \
  -d '{"question": "What does the contract say about termination?"}'
```

Webhooks are similar but unauthenticated-by-URL-secrecy: **Deploy → Webhook**
gives you `https://your-host/hooks/<token>/`; the POSTed JSON becomes the
trigger payload (`{{trigger.*}}` and Input-block fields).

Signed-in users can browse the whole REST API at `/api/docs/`; the raw OpenAPI
document is at `/api/schema/`. Errors are `{"detail": "…"}`, or
`{"field": ["…"]}` for invalid fields. `GET /api/runs/` is cursor-paginated:
`{next, previous, results}`, 50 per page (`?page_size=` up to 200).

## Architecture notes

- **Engine** (`execution/engine.py`): topologically sorts the node DAG and
  executes per-node with retries, per-step token/cost accounting, skip
  propagation along unfed branches, and pause/resume for approvals and budget
  gates. Runs execute against a **graph snapshot**, so edits and even deleting
  the pipeline never corrupt in-flight or historical runs (re-run works on the
  snapshot too).
- **Huey over Celery**: zero extra infrastructure — the queue lives in SQLite,
  and "immediate" mode means the default install needs no worker at all.
- **Vectors**: chunk embeddings are float32 rows in SQLite, searched with
  numpy cosine. Plenty fast up to tens of thousands of chunks; swap in
  pgvector/FAISS if you outgrow it.
- **Loops** run a sub-pipeline per item (bounded by `max_items` and
  `MAX_SUBWORKFLOW_DEPTH`) — the main graph itself stays acyclic.
- **Cron** is a dependency-free 5-field parser (`core/cronlite.py`), UTC, fired
  by a once-a-minute Huey periodic task with minute-stamp dedupe.

## Security caveats (read before exposing to the internet)

- This is a **single-trust-domain** app: anyone with an account can call any
  public URL via the HTTP block and run code via the Code block. The Code block uses
  a statically checked, restricted namespace (no imports, no private/dunder
  attributes) — defence in depth, **not** a real sandbox. With `DEBUG=false`,
  both open signup (`ALLOW_SIGNUP`) and the Code block (`ENABLE_CODE_BLOCK`)
  are **off by default**; never enable both on a public site.
- With `DEBUG=false` the app **won't start** (`migrate` and the worker stop)
  with the development `SECRET_KEY`, no `CREDENTIAL_ENCRYPTION_KEY`,
  `TASKS_EAGER=true`, or signup and the Code block both on. If you already
  stored credentials without an encryption key, set it to your current
  `SECRET_KEY` to keep them readable. Losing the key orphans them all.
- Pipelines **can't reach private addresses** (localhost, your LAN, cloud
  metadata), because webhook and API callers can influence the URLs they call.
  For a local Ollama or another internal service set
  `ALLOW_PRIVATE_NETWORK=true`; it is on by default only with `DEBUG=true`.
- A credential is only sent to its **allowed hosts**. Provider keys default to
  the provider's own host; “Custom API” credentials must list theirs.
- Uploaded and generated files need their owner's session, or the API key of
  the pipeline that made them (`/api/files/<id>/`).
- API keys, webhooks, users and sign-ins are rate-limited, and one pipeline
  takes at most `MAX_CONCURRENT_RUNS` runs at once from outside callers; beyond
  that they get a `429` with `Retry-After`. See `.env.example` for the values.
- Webhook URLs are bearer secrets — anyone with the URL can trigger (and pay
  for) runs. Rotate from the Deploy panel if leaked.
- Costs in the dashboard are **estimates** from `usage/pricing.py` (editable,
  goes stale). Budget caps therefore gate on estimates, and models missing
  from the table count as $0 — verify against your provider's billing.
- `DEBUG=true` and SQLite are development defaults. Behind a real domain: set
  `DEBUG=false`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, and put it behind
  TLS.

## Project layout

```
config/             settings, root urls, huey config
core/               dependency-free helpers: DAG sort, cron, chunking,
                    hash embeddings, safe expressions, templating
accounts/           auth pages + per-user default settings
connectors/         provider drivers, encrypted credentials, /api/providers
blocks/             block framework + 19 built-ins (not a Django app)
pipelines/          workflows, nodes/edges, versions, API keys, webhooks,
                    schedules, validation, import/export
execution/          runs, steps, engine, Huey tasks, public run/webhook views
knowledge_base/     KBs, documents, extraction, embedding, cosine search
usage/              usage records, pricing table, budgets, summary API
templates_library/  starter templates + publish/instantiate
frontend/           thin page views; templates/ + static/ hold the actual UI
```

MIT-style: it's your personal tool — read it, bend it, break it.
