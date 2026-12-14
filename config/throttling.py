"""Rate limits. Rates are ``AIFLOW["THROTTLE_RATES"]`` ("60/min", empty = off)
and counted in the default cache, which all web processes share in production.
"""
import hashlib
import math
from functools import wraps

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from rest_framework.throttling import SimpleRateThrottle


class _Throttle(SimpleRateThrottle):
    def get_rate(self):
        return settings.AIFLOW["THROTTLE_RATES"].get(self.scope) or None


class ApiThrottle(_Throttle):
    """The session API, per user. Everything there needs a login, so anonymous
    requests are turned away before they cost anything."""

    scope = "api"

    def get_cache_key(self, request, view):
        return f"throttle:api:{request.user.pk}" if request.user.is_authenticated else None


class _IdentThrottle(_Throttle):
    """For views outside DRF: limit whatever ``ident`` stands for."""

    def __init__(self, scope, ident):
        self.scope = scope
        # hashed: idents hold tokens and user names, and cache keys can end up on disk
        self.key_name = f"throttle:{scope}:{hashlib.sha256(str(ident).encode()).hexdigest()}"
        super().__init__()

    def get_cache_key(self, request, view):
        return self.key_name


def retry_after(scope, ident, request):
    """None when the call may go ahead, else the seconds to wait."""
    throttle = _IdentThrottle(scope, ident)
    if throttle.allow_request(request, None):
        return None
    return max(1, math.ceil(throttle.wait() or 1))


def too_many(detail, seconds):
    return JsonResponse({"detail": detail}, status=429, headers={"Retry-After": seconds})


def throttled(scope, ident, request):
    """A 429 response, or None when the call may go ahead."""
    seconds = retry_after(scope, ident, request)
    return too_many(f"Too many requests. Try again in {seconds} seconds.", seconds) if seconds else None


def limit_logins(view):
    """Slow down password guessing: a limit per client address and user name."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.method == "POST":
            address = SimpleRateThrottle.get_ident(None, request)
            username = request.POST.get("username", "").strip().lower()
            seconds = retry_after("login", f"{address} {username}", request)
            if seconds:
                return HttpResponse(f"Too many sign-in attempts. Try again in {seconds} seconds.", status=429,
                                    content_type="text/plain; charset=utf-8", headers={"Retry-After": seconds})
        return view(request, *args, **kwargs)
    return wrapper
