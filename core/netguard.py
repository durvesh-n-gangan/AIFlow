"""Outbound HTTP that can't be pointed at the internal network (SSRF guard).

URLs reach this code from webhook payloads, API callers and model output. Each
request, and each redirect it follows, is checked twice: before it is sent, and
again when the socket opens, which connects to the exact address that passed,
so a name can't resolve to something else in between.

If HTTP(S)_PROXY is set, the proxy opens the connection: the first check still
applies, the second is up to the proxy.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError
from urllib3.util.connection import create_connection

_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class BlockedRequest(requests.RequestException):
    """The target is not allowed. The message is safe to show to users."""


def resolve(host, port) -> list[str]:
    """Every address ``host`` stands for. The system resolver also normalises
    spellings such as ``2130706433`` and ``0x7f.1`` to 127.0.0.1."""
    return [info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


def _effective(address):
    """The IPv4 address an IPv6 one really leads to, if any."""
    ip = ipaddress.ip_address(address)
    if ip.version == 6:
        if ip in _NAT64:
            return ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
        return ip.ipv4_mapped or ip.sixtofour or ip
    return ip


def address_allowed(address, allow_private=False) -> bool:
    ip = _effective(address)
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False  # cloud metadata lives on link-local: never, not even with the opt-in
    return allow_private or (ip.is_global and not ip.is_reserved)


def host_matches(host, patterns) -> bool:
    """``api.example.com`` matches itself; ``*.example.com`` any subdomain."""
    host = (host or "").lower().rstrip(".")
    return any(host.endswith(p[1:]) if p.startswith("*.") else host == p
               for p in (str(pattern).lower() for pattern in patterns))


class _Policy:
    def __init__(self, allow_private, allowed_hosts):
        self.allow_private = allow_private
        self.allowed_hosts = allowed_hosts

    def addresses(self, host, port) -> list[str]:
        """The addresses we may connect to; raises BlockedRequest otherwise."""
        host = (host or "").strip("[]")
        if self.allowed_hosts is not None and not host_matches(host, self.allowed_hosts):
            if not self.allowed_hosts:
                raise BlockedRequest("This credential has no allowed hosts, so it can't be sent anywhere. "
                                     "Edit it and list the hosts it is for.")
            raise BlockedRequest(f"{host} is not an allowed host for this credential "
                                 f"(allowed: {', '.join(self.allowed_hosts)}).")
        try:
            found = resolve(host, port)
        except (OSError, UnicodeError):
            raise requests.ConnectionError(f"Could not resolve {host}.") from None
        if not found or not all(address_allowed(a, self.allow_private) for a in found):
            raise BlockedRequest(f"{host} is a private or internal address. "
                                 "Set ALLOW_PRIVATE_NETWORK=true on the server to allow local services.")
        return found


def _connect(connection, policy):
    error = None
    for address in policy.addresses(connection.host, connection.port):
        try:
            return create_connection((address, connection.port), connection.timeout,
                                     source_address=connection.source_address,
                                     socket_options=connection.socket_options)
        except TimeoutError:
            error = ConnectTimeoutError(connection, f"Connection to {connection.host} timed out.")
        except OSError as exc:
            error = NewConnectionError(connection, f"Failed to establish a new connection: {exc}")
    raise error


def _pool_classes(policy):
    """Pools whose sockets go to checked addresses. The host name is untouched,
    so the Host header, SNI and certificate checks work as usual."""
    class Http(HTTPConnection):
        def _new_conn(self):
            return _connect(self, policy)

    class Https(HTTPSConnection):
        def _new_conn(self):
            return _connect(self, policy)

    return {"http": type("HttpPool", (HTTPConnectionPool,), {"ConnectionCls": Http}),
            "https": type("HttpsPool", (HTTPSConnectionPool,), {"ConnectionCls": Https})}


class _GuardedAdapter(HTTPAdapter):
    def __init__(self, policy):
        self.policy = policy
        super().__init__()

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = _pool_classes(self.policy)

    def send(self, request, **kwargs):  # runs for the first request and for every redirect
        url = urlsplit(request.url)
        self.policy.addresses(url.hostname, url.port or (443 if url.scheme == "https" else 80))
        return super().send(request, **kwargs)


class _GuardedSession(requests.Session):
    def __init__(self, policy):
        super().__init__()
        self.policy = policy
        self.adapters.clear()  # also drops any scheme we don't guard
        for prefix in ("https://", "http://"):
            self.mount(prefix, _GuardedAdapter(policy))

    def get_redirect_target(self, resp):
        target = super().get_redirect_target(resp)
        if (target and self.policy.allowed_hosts is not None and resp.url.lower().startswith("https://")
                and target.lower().startswith("http://")):
            raise BlockedRequest("The server redirected to an unencrypted address; the credential was not sent there.")
        return target


def request(method, url, *, allow_private=False, allowed_hosts=None, **kwargs) -> requests.Response:
    """``requests.request`` behind the guard. Pass ``allowed_hosts`` whenever the
    request carries a secret: no hop may leave those hosts."""
    with _GuardedSession(_Policy(allow_private, allowed_hosts)) as session:
        return session.request(method, url, **kwargs)
