"""The one way this project makes outbound HTTP requests: ``core.netguard`` with
the server's settings applied. Don't call ``requests`` directly."""
from django.conf import settings
from requests import RequestException  # noqa: F401 (re-export for callers' except clauses)

from core import netguard
from core.netguard import BlockedRequest  # noqa: F401 (re-export)


def request(method, url, *, allowed_hosts=None, **kwargs):
    return netguard.request(method, url, allowed_hosts=allowed_hosts,
                            allow_private=settings.AIFLOW.get("ALLOW_PRIVATE_NETWORK", False), **kwargs)
