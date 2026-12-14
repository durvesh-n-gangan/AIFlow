"""The real settings, with every file they write moved to a throwaway folder."""
import os
from pathlib import Path

from config.settings import *  # noqa: F403
from config.settings import CACHES, DATABASES, HUEY

_DIR = Path(os.environ["AIFLOW_E2E_DIR"])  # no default: never fall back to data/

DATABASES = {"default": {**DATABASES["default"], "NAME": _DIR / "db.sqlite3"}}
CACHES = {"default": {**CACHES["default"], "LOCATION": _DIR / "cache"}}
HUEY = {**HUEY, "filename": str(_DIR / "huey.sqlite3")}
MEDIA_ROOT = _DIR / "media"
