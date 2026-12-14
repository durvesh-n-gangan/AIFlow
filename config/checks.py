"""Refuse to start in production with settings that are only safe for development.

These are plain checks (not ``--deploy`` ones) so that ``migrate`` and
``run_huey`` stop on them: every install runs one of the two when it starts.
"""
from django.conf import settings
from django.core.checks import Error, register

DEV_SECRET_KEY = "dev-only-insecure-key-change-me"


@register
def production_settings(app_configs, **kwargs):
    if settings.DEBUG:
        return []
    errors = []
    if settings.SECRET_KEY in ("", DEV_SECRET_KEY):
        errors.append(Error("SECRET_KEY is the public development key.", id="aiflow.E001",
                            hint="Set SECRET_KEY in .env to 50 or more random characters."))
    if not settings.CREDENTIAL_ENCRYPTION_KEY:
        errors.append(Error(
            "CREDENTIAL_ENCRYPTION_KEY is not set.", id="aiflow.E002",
            hint="Stored credentials depend on SECRET_KEY until you set it. To keep existing credentials "
                 "readable, set CREDENTIAL_ENCRYPTION_KEY to your current SECRET_KEY; on a new install use "
                 "any random string."))
    if settings.AIFLOW["ALLOW_SIGNUP"] and settings.AIFLOW["ENABLE_CODE_BLOCK"]:
        errors.append(Error("Open signup and the Code block are both on: any visitor could run Python on this server.",
                            id="aiflow.E003", hint="Set ALLOW_SIGNUP=false or ENABLE_CODE_BLOCK=false."))
    if settings.TASKS_EAGER:
        errors.append(Error("Runs would execute inside web requests, where the server kills long ones midway.",
                            id="aiflow.E004",
                            hint="Set TASKS_EAGER=false and run a worker: python manage.py run_huey"))
    return errors
