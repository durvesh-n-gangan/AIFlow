"""AIFlow settings — single-user/small-scale defaults, Postgres-ready."""
import os
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlparse

from .api_description import API_DESCRIPTION

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)


def _load_dotenv(path):
    """Tiny .env loader (KEY=VALUE lines, # comments) — avoids a dependency."""
    try:
        for line in Path(path).read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    except FileNotFoundError:
        pass


# AIFLOW_SKIP_DOTENV=1 lets tests and tooling ignore a developer's local .env.
if os.environ.get("AIFLOW_SKIP_DOTENV") != "1":
    _load_dotenv(BASE_DIR / ".env")


def env(key, default=None):
    return os.environ.get(key, default)


def env_bool(key, default=False):
    return str(env(key, str(default))).lower() in ("1", "true", "yes", "on")


SECRET_KEY = env("SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = env_bool("DEBUG", True)
ALLOWED_HOSTS = [h for h in env("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h]
CSRF_TRUSTED_ORIGINS = [o for o in env("CSRF_TRUSTED_ORIGINS", "").split(",") if o]

# --- production hardening (used by deploy/; harmless in dev) ----------------
# Behind nginx/Traefik/Caddy that terminates TLS and sets X-Forwarded-Proto:
if env_bool("BEHIND_PROXY", False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    USE_X_FORWARDED_HOST = True
# Secure cookies default ON whenever DEBUG=false; override with COOKIES_SECURE
# =false if you really serve plain HTTP on a LAN.
SESSION_COOKIE_SECURE = env_bool("COOKIES_SECURE", not env_bool("DEBUG", True))
CSRF_COOKIE_SECURE = env_bool("COOKIES_SECURE", not env_bool("DEBUG", True))
SECURE_SSL_REDIRECT = env_bool("SSL_REDIRECT", False)  # nginx/certbot does this
# Browsers that saw the site over HTTPS refuse plain HTTP for this long (30 days).
SECURE_HSTS_SECONDS = int(env("HSTS_SECONDS", "2592000" if SESSION_COOKIE_SECURE else "0"))
SILENCED_SYSTEM_CHECKS = [
    "security.W008",  # SSL redirect: the proxy does it
    "security.W005", "security.W021",  # HSTS for subdomains/preload: reaches beyond this site, the owner's call
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "drf_spectacular_sidecar",
    "huey.contrib.djhuey",
    "accounts",
    "connectors",
    "pipelines",
    "execution",
    "knowledge_base",
    "usage",
    "templates_library",
    "frontend",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "config.middleware.RequestIdMiddleware",
    "config.middleware.ContentSecurityPolicyMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# --- Database: SQLite by default; set DATABASE_URL=postgres://user:pass@host:5432/db to switch
# (needs `pip install -r requirements-postgres.txt`). The test suite reads
# AIFLOW_TEST_DATABASE_URL instead, so a developer's DATABASE_URL never leaks into tests.

def _database_config(url):
    if url.startswith(("postgres://", "postgresql://")):
        p = urlparse(url)
        return {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": unquote(p.path.lstrip("/")),
            "USER": unquote(p.username or ""),
            "PASSWORD": unquote(p.password or ""),
            "HOST": p.hostname or "",
            "PORT": p.port or 5432,
            "OPTIONS": dict(parse_qsl(p.query)),  # e.g. ?sslmode=require
            "CONN_MAX_AGE": int(env("DB_CONN_MAX_AGE", "60")),
            "CONN_HEALTH_CHECKS": True,
        }
    return {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": DATA_DIR / "db.sqlite3",
        "OPTIONS": {
            # web + worker share one file: WAL lets readers run during a write,
            # IMMEDIATE takes the write lock up front instead of failing mid-transaction.
            "timeout": 20,
            "transaction_mode": "IMMEDIATE",
            "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA busy_timeout=20000;",
        },
    }


DATABASES = {"default": _database_config(env("AIFLOW_TEST_DATABASE_URL", "") or env("DATABASE_URL", ""))}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = env("TIME_ZONE", "UTC")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = DATA_DIR / "staticfiles"
MEDIA_URL = "media/"
MEDIA_ROOT = DATA_DIR / "media"

# If whitenoise is installed (the Docker image does this), let the app serve
# its own static files — no nginx required in front. The classic VPS path
# serves /static/ from nginx instead and never installs whitenoise.
import importlib.util as _ilu  # noqa: E402

if _ilu.find_spec("whitenoise"):
    MIDDLEWARE.insert(1, "whitenoise.middleware.WhiteNoiseMiddleware")
    STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/login/"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"]
    + (["rest_framework.renderers.BrowsableAPIRenderer"] if DEBUG else []),
    "DEFAULT_THROTTLE_CLASSES": ["config.throttling.ApiThrottle"],  # rates: AIFLOW["THROTTLE_RATES"]
    # How many proxies to trust for the client address; without one, X-Forwarded-For is forgeable.
    "NUM_PROXIES": 1 if env_bool("BEHIND_PROXY", False) else 0,
    "UNAUTHENTICATED_USER": "django.contrib.auth.models.AnonymousUser",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

# --- API docs: /api/schema/ (OpenAPI 3.1) and /api/docs/. Swagger UI is served
# from our own static files (sidecar), never a CDN.
SPECTACULAR_SETTINGS = {
    "TITLE": "AIFlow API",
    "DESCRIPTION": API_DESCRIPTION,
    "VERSION": "1.0.0",
    "OAS_VERSION": "3.1.0",
    "SCHEMA_PATH_PREFIX": "/api/",
    "SERVE_PERMISSIONS": ["rest_framework.permissions.IsAuthenticated"],
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "config.api.document_errors",
        "execution.openapi.add_public_endpoints",
    ],
    "ENUM_NAME_OVERRIDES": {
        "RunStatusEnum": "execution.models.Run.STATUS",
        "RunModeEnum": "execution.models.Run.MODE",
        "RunStepStatusEnum": "execution.models.RunStep.STATUS",
        "DocumentStatusEnum": "knowledge_base.models.Document.STATUSES",
    },
}

# --- Cache: holds the rate-limit counters, so in production every web process
# must share it. Files under data/ do that without extra infrastructure.
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"} if DEBUG else {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": DATA_DIR / "cache",
        "OPTIONS": {"MAX_ENTRIES": 10000},  # the default (300) would evict live counters
    },
}

# --- Background tasks: Huey on SQLite (zero extra infrastructure).
# TASKS_EAGER=true (default) executes tasks inline so the app works with zero
# setup; set TASKS_EAGER=false and run `python manage.py run_huey` for a real
# worker (required for schedules and long async runs). Swappable to Celery —
# task entry points live in execution/tasks.py only.
TASKS_EAGER = env_bool("TASKS_EAGER", True)
HUEY = {
    "huey_class": "huey.SqliteHuey",
    "name": "aiflow",
    "filename": str(DATA_DIR / "huey.sqlite3"),
    "immediate": TASKS_EAGER,
    # max_delay: an idle worker looks for new runs at least once a second (huey's default is 10)
    "consumer": {"workers": int(env("HUEY_WORKERS", "2")), "periodic": True, "max_delay": 1.0},
}

# --- Email (Notification block). Console backend by default.
EMAIL_BACKEND = env("EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = env("EMAIL_HOST", "")
EMAIL_PORT = int(env("EMAIL_PORT", "587"))
EMAIL_HOST_USER = env("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", "aiflow@localhost")

# --- AIFlow-specific settings ---
# Key for encrypting stored provider API keys (BYOK). If unset, a key is
# derived from SECRET_KEY — fine for a personal install, but set it explicitly
# (any string; it is hashed) so rotating SECRET_KEY doesn't orphan credentials.
CREDENTIAL_ENCRYPTION_KEY = env("CREDENTIAL_ENCRYPTION_KEY", "")

AIFLOW = {
    # Both default to ON only in DEBUG. In production an open signup page plus the
    # Code block would let any visitor run Python on the server (see README).
    "ALLOW_SIGNUP": env_bool("ALLOW_SIGNUP", DEBUG),
    "ENABLE_CODE_BLOCK": env_bool("ENABLE_CODE_BLOCK", DEBUG),
    # Whether blocks, agent tools, KB ingest and provider base URLs may reach
    # private addresses (localhost, LAN), e.g. a local Ollama. ON only in DEBUG.
    "ALLOW_PRIVATE_NETWORK": env_bool("ALLOW_PRIVATE_NETWORK", DEBUG),
    "MAX_SUBWORKFLOW_DEPTH": int(env("MAX_SUBWORKFLOW_DEPTH", "5")),
    "MAX_AGENT_ITERATIONS": int(env("MAX_AGENT_ITERATIONS", "12")),
    "SYNC_RUN_TIMEOUT": int(env("SYNC_RUN_TIMEOUT", "120")),  # seconds, API mode ?sync=1
    "HTTP_BLOCK_TIMEOUT": int(env("HTTP_BLOCK_TIMEOUT", "60")),
    # Behind nginx: the internal location that maps to MEDIA_ROOT, so nginx sends
    # files after the app has checked access. Empty = the app streams them.
    "X_ACCEL_PREFIX": env("X_ACCEL_PREFIX", ""),
    # Requests allowed per API key, webhook, signed-in user, and (login) client
    # address + user name. Empty = no limit.
    "THROTTLE_RATES": {
        "public_run": env("THROTTLE_PUBLIC_RUN", "60/min"),
        "webhook": env("THROTTLE_WEBHOOK", "60/min"),
        "api": env("THROTTLE_API", "600/min"),
        "login": env("THROTTLE_LOGIN", "5/min"),
    },
    # Queued + running runs one pipeline may have before API and webhook callers get a 429.
    "MAX_CONCURRENT_RUNS": int(env("MAX_CONCURRENT_RUNS", "10")),
    "STEP_IO_TRUNCATE": int(env("STEP_IO_TRUNCATE", "20000")),  # chars stored per value
    # A running run with no step progress for this long is marked failed by
    # the worker's reaper (crashed/killed worker, gunicorn timeout in eager mode).
    "RUN_STALE_AFTER": int(env("RUN_STALE_AFTER", "1800")),
}

# --- Logging: one JSON object per line on stdout (journald / docker logs).
LOG_LEVEL = env("LOG_LEVEL", "INFO")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": "config.logging.JsonFormatter"}},
    "handlers": {"stdout": {"class": "logging.StreamHandler", "formatter": "json"}},
    "root": {"handlers": ["stdout"], "level": "WARNING"},
    "loggers": {
        "aiflow": {"handlers": ["stdout"], "level": LOG_LEVEL, "propagate": False},
        "django.request": {"handlers": ["stdout"], "level": "WARNING", "propagate": False},
        "huey": {"handlers": ["stdout"], "level": "INFO", "propagate": False},
    },
}
