# AIFlow — Complete Guide

*Everything you need to understand, run, deploy, and extend this project.*

This document is longer than the README on purpose. The README is the quick
"how do I start it" card; this is the "how does the whole thing actually work"
manual. Read the parts you need.

---

## Table of contents

1. [What AIFlow is](#1-what-aiflow-is)
2. [The tech stack (and why each piece)](#2-the-tech-stack-and-why-each-piece)
3. [Big-picture architecture](#3-big-picture-architecture)
4. [How a pipeline runs, step by step](#4-how-a-pipeline-runs-step-by-step)
5. [The apps, one by one](#5-the-apps-one-by-one)
6. [Key design decisions (and their trade-offs)](#6-key-design-decisions-and-their-trade-offs)
7. [Running it locally](#7-running-it-locally)
8. [Configuration reference (.env)](#8-configuration-reference-env)
9. [Deploying to a VPS (real website)](#9-deploying-to-a-vps-real-website)
10. [Deploying with Docker](#10-deploying-with-docker)
11. [Using the app](#11-using-the-app)
12. [The four ways to trigger a pipeline](#12-the-four-ways-to-trigger-a-pipeline)
13. [Extending it: add your own block](#13-extending-it-add-your-own-block)
14. [Extending it: add your own provider](#14-extending-it-add-your-own-provider)
15. [Security model — read before going public](#15-security-model--read-before-going-public)
16. [Troubleshooting](#16-troubleshooting)
17. [Glossary](#17-glossary)

---

## 1. What AIFlow is

AIFlow is a **self-hosted, low-code platform for building AI pipelines**. You
drag blocks onto a canvas, wire their outputs to inputs, and press Run. A
pipeline can call language models, run autonomous agents with tools, search
your own documents (RAG), branch on conditions, loop, pause for human
approval, call external APIs, and more.

It is a **website you run yourself**, not a desktop app and not a hosted
service. You bring your own API keys ("BYOK") for whichever model providers you
want, and a single pipeline can mix several providers — cheap model here,
frontier model there, a private local model somewhere else.

Think of it as a self-hosted, developer-friendly cousin of tools like Zapier,
n8n, or Flowise, but centered on AI/LLM workflows and fully under your control.

**Rough size:** ~6,700 lines of Python across 11 areas, ~1,600 lines of
vanilla JavaScript for the editor, 14 HTML templates, one CSS file. No frontend
build step, no `node_modules`, no CDN dependency.

---

## 2. The tech stack (and why each piece)

| Layer | Technology | Why it was chosen |
|---|---|---|
| Web framework | **Django 5** | Batteries included: ORM, auth, admin, migrations, sessions. Mature and boring in the best way. |
| API layer | **Django REST Framework (DRF)** | The whole editor is a JS client talking to a REST API. DRF gives serializers, viewsets, and routing cheaply. |
| Background jobs | **Huey** (with SqliteHuey) | Runs pipelines and scheduled tasks off the request thread. Chosen over Celery because its queue lives *in SQLite* — zero extra infrastructure (no Redis/RabbitMQ required). |
| Database | **SQLite** (default), Postgres optional | Zero-setup for a personal instance. Swap to Postgres via one env var if you scale up. |
| Vector search | **NumPy** | Embeddings are stored as float32 blobs and searched with cosine similarity in NumPy. No pgvector/FAISS needed at personal scale. |
| Encryption | **cryptography** (Fernet) | Provider API keys are encrypted at rest. |
| HTTP client | **requests** | All outbound provider/API calls. |
| PDF/text extraction | **pypdf** (+ optional python-docx) | Ingesting documents into knowledge bases. |
| Frontend | **Vanilla JS + one CSS file** | The canvas editor is hand-written. No React, no bundler — you can open the files and read them. Static files can be served by Django/WhiteNoise or nginx. |
| Production web server | **Gunicorn** | WSGI server behind nginx (VPS) or exposed directly (Docker + WhiteNoise). |
| TLS / reverse proxy | **nginx + certbot** (VPS path) | Free auto-renewing HTTPS via Let's Encrypt. |

**Language/runtime:** Python 3.11+ on the backend, browser-native ES (no
transpilation) on the frontend.

---

## 3. Big-picture architecture

```
                         ┌─────────────────────────────────────────┐
   Browser               │              Django project              │
 ┌──────────┐            │                                          │
 │  Editor  │  REST/JSON │  frontend/  ──renders──►  templates/     │
 │ (canvas, │◄──────────►│      │                    static/ (JS/CSS)│
 │  vanilla │            │      │                                    │
 │   JS)    │            │  ┌───▼─────────── /api/ ──────────────┐  │
 └──────────┘            │  │ DRF viewsets across 7 apps          │  │
                         │  │  connectors  pipelines  execution   │  │
 ┌──────────┐   X-API-Key│  │  knowledge_base  usage  templates   │  │
 │ External │◄──────────►│  │  accounts                            │  │
 │ callers  │  /api/run/ │  └───┬─────────────────────────────────┘  │
 │ webhooks │  /hooks/   │      │                                    │
 └──────────┘            │      ▼                                    │
                         │  execution/engine.py  ── the DAG runner  │
                         │      │                                    │
                         │      ├── blocks/  (19 block types)        │
                         │      ├── connectors/providers/ (11 LLMs)  │
                         │      ├── knowledge_base/ (RAG search)     │
                         │      └── usage/ (cost + budget checks)    │
                         │                                          │
                         │  Huey worker ◄── queued runs + schedules │
                         │      │                                    │
                         │      ▼                                    │
                         │  SQLite: app data + Huey queue + vectors │
                         └─────────────────────────────────────────┘
```

**The mental model:** the browser is a thin client. Everything meaningful
happens server-side. The editor just reads/writes JSON (`the graph`) and polls
run status. When you press Run, the graph is snapshotted and handed to the
engine, which walks the node DAG and executes each block.

---

## 4. How a pipeline runs, step by step

This is the single most important flow to understand.

1. **You press Run** (in the editor, via the run form, the API, a webhook, or a
   schedule). A `Run` row is created and the current graph is **copied into it
   as a snapshot**.
2. **The run is dispatched.** With `TASKS_EAGER=true` (default) it executes
   inline in the request; with `TASKS_EAGER=false` it's queued to Huey and a
   worker picks it up.
3. **The engine** (`execution/engine.py`) topologically sorts the nodes
   (`core/dag.py`) so every block runs after the blocks feeding it.
4. **For each node in order**, the engine:
   - gathers inputs from upstream blocks' outputs (following the edges),
   - builds a `Ctx` object (the block's view of the world: inputs, config,
     variables, trigger data, and a `services` bundle),
   - calls the block's `run(ctx)` method,
   - records a `RunStep` with status, inputs, outputs, logs, token counts, cost,
   - propagates "skip" down branches that weren't taken (e.g. the untaken side
     of a router).
5. **LLM/embedding calls** go through `ctx.services`, which routes to the right
   provider driver using your encrypted credential, then records usage and cost
   and checks budget caps.
6. **Pauses.** If a block raises `PauseExecution` (a human-approval block, or a
   budget cap being hit), the run stops in `waiting` state and the step stores
   what it needs to resume. You approve/reject on the run page, and the engine
   resumes from exactly where it left off.
7. **Terminal states:** `succeeded`, `failed`, or `cancelled`. Outputs from
   `output` blocks become the run's result (and the API response body).

Because runs execute against a **snapshot**, you can edit or even delete a
pipeline while a run is in flight (or re-run an old one) without corruption.

---

## 5. The apps, one by one

Django organizes code into "apps." Here's each one and what it owns.

**`core/`** (~400 lines, no Django dependency) — pure algorithms, unit-tested in
isolation: DAG topological sort + cycle detection, a dependency-free 5-field
cron parser, safe expression evaluation (for router conditions), text chunking,
a hash-based offline embedder, and the `{{ }}` templating engine.

**`config/`** — Django project settings, root URL routing, WSGI/ASGI entry
points, and Huey configuration.

**`accounts/`** — login/signup pages and per-user default settings (default
chat/embed credential and model, notification email).

**`connectors/`** (~700 lines) — the provider drivers (OpenAI, Anthropic,
Gemini, Groq, Mistral, OpenRouter, Together, HuggingFace, Ollama, any
OpenAI-compatible server, and a generic authenticated HTTP API), the
`Credential` model with **Fernet-encrypted** secrets, and `/api/providers/`
(the metadata the editor uses to build credential and model pickers).

**`blocks/`** (~1,600 lines) — the block framework plus 19 built-in blocks. A
block is a small class declaring `inputs`, `outputs`, `config`, and a
`run(ctx)` method. The editor's config panel is generated *from each block's
schema*, so adding a block needs zero frontend changes. Blocks: LLM, prompt
template, model compare, image generate, agent (ReAct + tools), multi-agent
(sequential/supervisor/debate), router, loop, merge, sub-workflow, approval,
HTTP request, code, RAG search, memory, notify, file→text, input, output.

**`pipelines/`** (~700 lines) — the `Workflow` and its `Node`/`Edge` graph,
`Variable`s, versioning (a snapshot on every save, restorable), per-pipeline
API keys, webhook triggers, cron schedules, graph validation, and JSON
import/export.

**`execution/`** (~980 lines) — the heart: `Run`/`RunStep`/`MemoryStore`
models, the DAG **engine**, the `services` bundle, the Huey tasks (run a
pipeline, ingest a document, fire schedules once a minute), and the public
`/api/run/<uuid>/` + `/hooks/<token>/` entry points.

**`knowledge_base/`** (~450 lines) — knowledge bases and documents, text
extraction (PDF/DOCX/MD/TXT/CSV/JSON/HTML), chunking, embedding (via a provider
API or the offline built-in embedder), and NumPy cosine search — exposed both
as a block and as an agent tool.

**`usage/`** (~285 lines) — a per-call `UsageRecord`, an editable pricing table
for cost estimation, monthly `BudgetLimit` caps (which pause runs instead of
overspending), and the usage-dashboard summary API.

**`templates_library/`** (~300 lines) — starter templates (4 built-ins seeded
by a management command) with publish/instantiate. Credentials are stripped on
publish so sharing a template never leaks keys.

**`frontend/`** (~90 lines) — thin page views that just render the HTML shells;
the real UI lives in `templates/` and `static/`.

---

## 6. Key design decisions (and their trade-offs)

**Snapshot-based runs.** Each run copies the graph. *Benefit:* edits and
deletes never corrupt in-flight or historical runs; re-run is trivial. *Cost:*
a little storage per run.

**Huey in immediate mode by default.** `TASKS_EAGER=true` means runs execute
inline with no worker process. *Benefit:* the base install is literally
`runserver` — nothing else. *Cost:* long runs block the request, and schedules
don't fire. Flip to `false` + run a worker for real background execution.

**SQLite everywhere by default** (app data *and* the Huey queue *and* vector
blobs). *Benefit:* one file, zero services. *Cost:* not built for high
concurrency; set `DATABASE_URL` to Postgres if you push it.

**NumPy cosine search instead of a vector DB.** *Benefit:* no extra
infrastructure, fine to tens of thousands of chunks. *Cost:* linear scan; swap
in pgvector/FAISS if you outgrow it.

**Schema-driven editor.** The frontend renders each block's config UI from its
declared schema. *Benefit:* new blocks are backend-only. *Cost:* the config
field types are a fixed vocabulary (though a generous one).

**Migrations ship with the code.** You only ever run `migrate`. *Benefit:* every
install has the same, reviewed schema, and upgrades can carry data along.
*Cost:* a model change needs its migration in the same commit (see
`docs/adr/0004-commit-migrations.md`).

**Cost figures are estimates** from an editable pricing table
(`usage/pricing.py`). Models not in the table count as $0. Always reconcile
against your provider's real bill.

---

## 7. Running it locally

**Prerequisites:** Python 3.11 or newer.

```bash
# 1. install dependencies
pip install -r requirements.txt

# 2. create your config and set the two required secrets inside it
cp .env.example .env
#    - SECRET_KEY: any long random string
#    - CREDENTIAL_ENCRYPTION_KEY: generate with:
#      python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

# 3. create the database schema
python manage.py migrate

# 4. create your login
python manage.py createsuperuser

# 5. (optional) install the 4 starter templates
python manage.py seed_templates

# 6. run it
python manage.py runserver
```

Open **http://127.0.0.1:8000/**, sign in, add a credential under **Credentials**,
then create a pipeline or instantiate a template.

**Optional background worker** (needed only for schedules and true async runs):
set `TASKS_EAGER=false` in `.env`, then in a second terminal run
`python manage.py run_huey`.

---

## 8. Configuration reference (.env)

| Variable | Default | Meaning |
|---|---|---|
| `SECRET_KEY` | *(insecure dev default)* | Django's crypto seed. **Set a real one.** |
| `CREDENTIAL_ENCRYPTION_KEY` | *(derived from SECRET_KEY)* | Fernet key encrypting stored API keys. Set it; losing it orphans all credentials. |
| `DEBUG` | `true` | Verbose errors + relaxed cookies. **`false` in production.** |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated hostnames allowed to serve the site. |
| `CSRF_TRUSTED_ORIGINS` | *(empty)* | Full origins (e.g. `https://flow.example.com`) trusted for POSTs. |
| `ALLOW_SIGNUP` | `= DEBUG` | Whether the public `/signup/` page works. Never together with the Code block in production: the app won't start. |
| `TASKS_EAGER` | `true` | `true` = run inline (no worker); `false` = queue to Huey (needs `run_huey`, enables schedules). |
| `ENABLE_CODE_BLOCK` | `= DEBUG` | Whether the Code block is usable. Leave off if untrusted users have accounts. |
| `ALLOW_PRIVATE_NETWORK` | `= DEBUG` | Whether pipelines may reach localhost and your LAN, e.g. a local Ollama. |
| `DATABASE_URL` | *(SQLite)* | Set to a `postgres://…` URL to use Postgres. |
| `EMAIL_BACKEND` etc. | console | The Notify block + approval emails. Console prints to stdout; configure SMTP for real mail. |
| `BEHIND_PROXY` | `false` | `true` makes Django trust `X-Forwarded-Proto` from nginx/Traefik/Caddy. |
| `COOKIES_SECURE` | `= not DEBUG` | Force HTTPS-only cookies. |
| `SSL_REDIRECT` | `false` | Let Django force HTTPS (usually leave off; nginx/certbot handles it). |
| `SYNC_RUN_TIMEOUT` | `120` | Seconds the API's `?sync=1` waits for a result. |
| `MAX_SUBWORKFLOW_DEPTH` | `5` | Loop/sub-workflow nesting limit. |
| `MAX_AGENT_ITERATIONS` | `12` | Max ReAct steps before an agent gives up. |
| `HTTP_BLOCK_TIMEOUT` | `60` | Timeout for the HTTP request block. |
| `MAX_CONCURRENT_RUNS` | `10` | Active runs one pipeline may have before API and webhook callers get a `429`. |

`.env.example` lists the rest (rate limits, HSTS, nginx file serving).

With `DEBUG=false` the app refuses to start with the development `SECRET_KEY`, no
`CREDENTIAL_ENCRYPTION_KEY`, or `TASKS_EAGER=true`; the message says what to change.

---

## 9. Deploying to a VPS (real website)

This turns a fresh Ubuntu server into a live HTTPS website with one command.

1. Rent the cheapest **Ubuntu 22.04 / 24.04** VPS (Hostinger, DigitalOcean,
   Hetzner, AWS Lightsail — all equivalent for this).
2. Point a DNS **A record** at the server's IP, e.g.
   `flow.yourdomain.com → 203.0.113.10`.
3. Put the code on the server and run the setup script as root:

```bash
git clone <your-repo> /opt/aiflow      # or scp the zip and unzip to /opt/aiflow
cd /opt/aiflow
sudo bash deploy/setup_vps.sh flow.yourdomain.com
```

**What the script does** (all idempotent — safe to re-run):
installs nginx + certbot + python venv tools; creates a locked-down `aiflow`
system user; builds a virtualenv and installs deps + gunicorn; generates
`.env` with fresh secrets and production defaults (`DEBUG=false`, signups off,
`TASKS_EAGER=false`); runs migrations and `collectstatic`; prompts you to
create the admin user; seeds templates; installs two **systemd services** —
`aiflow` (gunicorn web) and `aiflow-worker` (pipelines + schedules); wires the
nginx site; and fetches a free auto-renewing **Let's Encrypt** certificate.

Result: **https://flow.yourdomain.com**, surviving reboots.

**Day-2 operations:**

```bash
sudo systemctl status aiflow aiflow-worker   # health
sudo journalctl -u aiflow -f                 # web logs
sudo journalctl -u aiflow-worker -f          # run/schedule logs
sudo bash deploy/update.sh                   # ship a new version (pull→migrate→restart)
```

**Files involved** (all in `deploy/`): `setup_vps.sh`, `update.sh`,
`aiflow.service`, `aiflow-worker.service`, `nginx.conf`. Each script's header
documents exactly what it touches and how to undo it.

---

## 10. Deploying with Docker

If your VPS uses a deploy panel (Coolify, Dokploy, CapRover) or you just prefer
containers, the image is self-contained — gunicorn + WhiteNoise serve
everything, so **no nginx is required**.

```bash
cp .env.example .env    # set secrets; DEBUG=false; TASKS_EAGER=false;
                        # BEHIND_PROXY=true; ALLOWED_HOSTS + CSRF_TRUSTED_ORIGINS = your domain
docker compose up -d --build
```

This starts a `web` container on port 8000 and a `worker` container, both
sharing one `aiflow-data` volume (holds SQLite, uploads, vectors). Put your
panel's proxy (or any reverse proxy) in front for the domain and HTTPS.

`Dockerfile` builds the image; `deploy/docker-entrypoint.sh` runs migrations and
collects static files (web role only) then launches either gunicorn or the worker;
`docker-compose.yml` wires the two together.

---

## 11. Using the app

- **Credentials** — add an API key for any provider. Keys are encrypted; blocks
  reference them per-node, so one pipeline can mix providers.
- **Pipelines** — the canvas. Drag blocks from the palette, drag from an output
  port dot to an input port to wire them. Click a block to configure it in the
  right panel. Ports are color-typed and the editor blocks incompatible wires.
- **Templates** — instantiate a starter (then wire in your own credentials), or
  publish one of your pipelines (credentials stripped).
- **Knowledge** — create a knowledge base, drop in files/URLs/text, and it's
  searchable from a RAG Search block or an agent's `kb_search` tool.
- **Runs** — every execution, live. Click one to see per-step inputs/outputs,
  logs, tokens, cost; approve/reject human-in-the-loop steps here.
- **Usage** — spend and tokens by day/provider/model/pipeline, plus monthly
  budget caps.
- **Settings** — default credential + model so most blocks need no per-node key.

---

## 12. The four ways to trigger a pipeline

1. **Interactive** — the editor's Run button, or the standalone run form at
   `/pipelines/<uuid>/run/`. Fields come from your Input block.
2. **HTTP API** — create a key in the editor's Deploy → API panel, then:
   ```bash
   # discover the input schema
   curl -H "X-API-Key: pk_…" https://your-host/api/run/<uuid>/
   # run and wait for the result
   curl -X POST "https://your-host/api/run/<uuid>/?sync=1" \
     -H "X-API-Key: pk_…" -H "Content-Type: application/json" \
     -d '{"question": "…"}'
   ```
3. **Webhook** — Deploy → Webhook gives a secret URL `https://your-host/hooks/<token>/`;
   the POSTed JSON becomes the trigger payload. No API key (the URL *is* the
   secret — rotate it if leaked).
4. **Schedule** — Deploy → Schedules, a 5-field UTC cron. **Only fires when the
   worker is running** (`TASKS_EAGER=false` + `run_huey`, which the VPS/Docker
   setups do automatically).

---

## 13. Extending it: add your own block

A block is a small class. This is the whole contract:

```python
# blocks/builtin/my_block.py
from ..base import Block, register, inp, outp, cfg

@register
class UppercaseBlock(Block):
    key = "uppercase"                 # unique id
    label = "Uppercase"               # shown in the palette
    category = "Data"                 # palette group
    description = "Uppercases the incoming text."
    icon = "⇧"
    inputs  = [inp("text", "text")]                 # typed input port(s)
    outputs = [outp("result", "text")]              # typed output port(s)
    config  = [cfg("suffix", "text", "Append", default="")]  # config panel fields

    def run(self, ctx):
        value = ctx.inputs.get("text") or ""
        return {"result": value.upper() + ctx.config.get("suffix", "")}
```

Save it under `blocks/builtin/` and make sure it's imported at startup. That's
it — the palette entry and the config-panel UI are generated from the schema.
Inside `run`, `ctx` gives you `.inputs`, `.config`, `.variables`, `.trigger`,
`.render()` for `{{ }}` templating, `.llm(...)`, `.embed_texts(...)`,
`.http(...)` for web requests (never `requests` directly), `.open_file(...)` for
file inputs, `.log(...)`, and `.require(key)`. Raise `PauseExecution` to pause for approval;
raise `BlockError` for a clean failure.

Config field types available: `text, textarea, number, checkbox, select, json,
keyvalue, credential, model, kb, workflow, fields, routes, tools, agents`.
Port types: `text, number, boolean, json, list, file, image, any`.

---

## 14. Extending it: add your own provider

Provider drivers live in `connectors/providers/`. Implement the small interface
(`meta()`, `chat()`, optionally `embed()`, `ping()`) and register it. `meta()`
declares the credential fields, capabilities, and suggested model lists that the
editor's pickers read. The generic `openai_compatible` and `custom_api`
providers already cover most OpenAI-shaped and arbitrary HTTP APIs without new
code.

---

## 15. Security model — read before going public

AIFlow is a **single-trust-domain** application: it assumes everyone with an
account is trusted. Specifically:

- **The HTTP block** can call any public URL (private addresses need
  `ALLOW_PRIVATE_NETWORK=true`), and **the Code block** runs Python in a
  restricted namespace that stops *accidents*, not a determined attacker. If
  untrusted people can get accounts, keep `ENABLE_CODE_BLOCK` off and treat the
  HTTP block as a capability you're granting them.
- **Credentials only go to their allowed hosts**, and uploaded files only to their
  owner or the API key of the pipeline that made them.
- **Set `CREDENTIAL_ENCRYPTION_KEY`** before storing any real API key. With the
  unset default a key is derived from `SECRET_KEY`, which is weaker; and if you
  ever lose/change the key, every stored credential becomes undecryptable.
- **Webhook URLs are bearer secrets** — anyone with the URL can trigger (and pay
  for) runs. Rotate from the Deploy panel if one leaks.
- **Budget caps gate on cost *estimates*.** Models missing from the pricing
  table count as $0, so a budget can be silently overspent by an untracked
  model. Reconcile with your provider's billing.
- **Production hygiene:** `DEBUG=false`, real `ALLOWED_HOSTS` and
  `CSRF_TRUSTED_ORIGINS`, HTTPS in front (the VPS script does all of this). Keep
  signups off (`ALLOW_SIGNUP=false`) unless you truly want open registration.

---

## 16. Troubleshooting

**`migrate` stops with `aiflow.E001`–`E004`** — a production setting in `.env` is
missing or unsafe. The hint under each error says what to set.

**“… is a private or internal address”** — pipelines can't reach your own network by
default in production. Set `ALLOW_PRIVATE_NETWORK=true` if you need it (e.g. for Ollama).

**Schedules never fire** — schedules only run when a worker is running. Set
`TASKS_EAGER=false` and start `python manage.py run_huey` (the VPS/Docker setups
do this via the `aiflow-worker` service/container).

**A block says "no credential selected"** — either pick a credential on that
block or set a default under Settings.

**Costs look wrong / show $0** — the model isn't in `usage/pricing.py`. Add its
prefix and per-million-token rates; it's a plain editable table.

**certbot failed during VPS setup** — usually DNS hasn't propagated yet. The
site still works over HTTP; re-run `certbot --nginx -d your-domain --redirect`
once the A record resolves.

**Static files missing in production** — run `python manage.py collectstatic`
(the deploy scripts do this) and ensure nginx serves `/static/` from
`data/staticfiles/`, or that WhiteNoise is installed (the Docker image does
this automatically).

---

## 17. Glossary

- **Block** — one node type on the canvas (LLM, router, agent, …).
- **Node** — one instance of a block placed in a pipeline.
- **Edge** — a wire from one node's output port to another's input port.
- **Graph** — the nodes + edges that make up a pipeline.
- **Run** — one execution of a pipeline, against a snapshot of its graph.
- **RunStep** — the record of one node executing within a run.
- **BYOK** — "bring your own key": you supply provider API keys.
- **RAG** — retrieval-augmented generation: searching your documents and feeding
  the results to a model.
- **ReAct** — the reason-act-observe loop an agent uses to call tools.
- **DAG** — directed acyclic graph; the shape a valid pipeline forms.
- **Snapshot** — the frozen copy of a graph a run executes against.
- **Huey** — the background task queue that runs pipelines and schedules.
- **Fernet** — the symmetric encryption scheme protecting stored API keys.
```
