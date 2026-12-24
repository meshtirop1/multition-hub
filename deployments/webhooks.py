"""
Outbound webhooks that cannot be aimed at our own network.

A client chooses the address, so it is treated as hostile: HTTPS only, every address the name resolves
to must be public, the connection goes to an address that was checked (a second DNS lookup could give a
different answer), and redirects are never followed.
"""

from __future__ import annotations

import http.client
import io
import ipaddress
import re
import socket
import ssl
import time
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.utils.encoding import iri_to_uri

# 443 is the HTTPS port and 8443 is the usual second one on hospital gateways. Any other port would let
# a client use this server to probe or reach services that were never meant to receive webhooks.
ALLOWED_PORTS = (443, 8443)

CONNECT_TIMEOUT_SECONDS = 5
TOTAL_TIMEOUT_SECONDS = 10
MAX_ADDRESSES_TRIED = 3
MAX_RESPONSE_BYTES = 64 * 1024
USER_AGENT = 'Multition-Webhooks/1.0'

_HOST_NAME = re.compile(r'[a-z0-9_-]{1,63}(\.[a-z0-9_-]{1,63})+')
_NUMERIC_LABEL = re.compile(r'[0-9]+|0x[0-9a-f]*')
_LOCAL_SUFFIXES = ('.localhost', '.localdomain', '.local', '.internal', '.intranet', '.lan', '.home.arpa')

# 6to4 relay addresses: Python counts them as global, but they lead into an IPv6 tunnel.
_SIX_TO_FOUR_RELAY = ipaddress.ip_network('192.88.99.0/24')
# Only this IPv6 block is handed out for the public internet. Everything outside it is refused, which
# covers loopback, link-local, site-local, multicast, IPv4-mapped (::ffff:0:0/96), IPv4-compatible
# (::/96) and NAT64 (64:ff9b::/96 and 64:ff9b:1::/48) addresses.
_PUBLIC_IPV6 = ipaddress.ip_network('2000::/3')
# Ranges inside that block that carry an IPv4 address (Teredo, 6to4) or are not for public use.
_REFUSED_IPV6 = tuple(ipaddress.ip_network(n) for n in ('2001::/23', '2001:db8::/32', '2002::/16', '3fff::/20'))
# ISATAP marks an IPv4 address in the last 32 bits with one of these values just before it.
_ISATAP_MARKERS = (0x00005EFE, 0x02005EFE)


class UnsafeWebhookUrl(ValueError):
    """The address is not one we are willing to call. Trying again will not help."""


class WebhookDeliveryFailed(RuntimeError):
    """The address is acceptable but the call did not succeed."""


def is_public_address(raw: str) -> bool:
    """True only for an ordinary public internet address. Raises ValueError if it is not an IP address."""
    ip = ipaddress.ip_address(raw)
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        return False
    if ip.version == 4:
        return ip not in _SIX_TO_FOUR_RELAY
    if ip not in _PUBLIC_IPV6 or any(ip in network for network in _REFUSED_IPV6):
        return False
    return (int(ip) >> 32) & 0xFFFFFFFF not in _ISATAP_MARKERS


def _parse(url: str) -> tuple[str, int, str]:
    """Split an address into host, port and request target, applying every check that needs no DNS."""
    try:
        parts = urlsplit(url.strip())
        port = 443 if parts.port is None else parts.port
        host = parts.hostname or ''
        if ':' not in host:
            host = host.encode('idna').decode('ascii').lower().rstrip('.')
    except ValueError as exc:
        raise UnsafeWebhookUrl('The webhook address is not a valid URL.') from exc
    if parts.scheme != 'https':
        raise UnsafeWebhookUrl('The webhook address must start with https://.')
    if '@' in parts.netloc:
        raise UnsafeWebhookUrl('The webhook address must not contain a user name or password.')
    if not host:
        raise UnsafeWebhookUrl('The webhook address is not a valid URL.')
    if port not in ALLOWED_PORTS:
        raise UnsafeWebhookUrl('The webhook address must use port 443 or 8443.')
    try:
        public = is_public_address(host)
    except ValueError:
        # Short forms such as 127.1 or 0x7f.0.0.1 are not host names but still resolve to an address.
        public = (
            _HOST_NAME.fullmatch(host) is not None
            and not _NUMERIC_LABEL.fullmatch(host.rsplit('.', 1)[-1])
            and not host.endswith(_LOCAL_SUFFIXES)
        )
    if not public:
        raise UnsafeWebhookUrl('The webhook address must be on the public internet, not a private network.')
    target = iri_to_uri(parts.path) or '/'
    return host, port, f'{target}?{iri_to_uri(parts.query)}' if parts.query else target


def validate_webhook_url(url: str) -> None:
    """Model, form and admin check. Does no DNS lookup: the resolved address is checked on every delivery."""
    try:
        _parse(url)
    except UnsafeWebhookUrl as exc:
        raise ValidationError(str(exc), code='unsafe_webhook_url') from exc


def resolve_public_addresses(host: str, port: int) -> list[str]:
    """Look the host up once. One private answer among public ones is enough to refuse it."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise WebhookDeliveryFailed('The webhook host name could not be resolved.') from exc
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    if not addresses:
        raise WebhookDeliveryFailed('The webhook host name could not be resolved.')
    if not all(is_public_address(address) for address in addresses):
        raise UnsafeWebhookUrl('The webhook host name resolves to a private or reserved address.')
    return addresses


def _seconds_left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError('The webhook call took too long.')
    return left


class _BoundedReader(io.RawIOBase):
    """Reads a response with one overall deadline and size limit, so a slow or endless reply cannot hold a worker."""

    def __init__(self, sock, deadline: float):
        self._sock = sock
        self._deadline = deadline
        self._bytes_left = MAX_RESPONSE_BYTES

    def makefile(self, *_args, **_kwargs):
        return io.BufferedReader(self)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        if self._bytes_left <= 0:
            raise WebhookDeliveryFailed('The client address sent an oversized reply.')
        self._sock.settimeout(_seconds_left(self._deadline))
        count = self._sock.recv_into(memoryview(buffer)[: self._bytes_left])
        self._bytes_left -= count
        return count


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connects only to checked IP addresses while verifying the certificate against the host name."""

    def __init__(self, host: str, port: int, addresses: list[str], deadline: float):
        self._tls = ssl.create_default_context()
        super().__init__(host, port, context=self._tls)
        self._addresses = addresses[:MAX_ADDRESSES_TRIED]
        self._deadline = deadline

    def connect(self):
        raw = None
        for position, address in enumerate(self._addresses, start=1):
            timeout = min(CONNECT_TIMEOUT_SECONDS, _seconds_left(self._deadline))
            try:
                raw = socket.create_connection((address, self.port), timeout)
                break
            except OSError:
                if position == len(self._addresses):
                    raise
        try:
            raw.settimeout(_seconds_left(self._deadline))
            self.sock = self._tls.wrap_socket(raw, server_hostname=self.host)
            self.sock.settimeout(_seconds_left(self._deadline))
        except Exception:
            raw.close()
            raise

    def read_status(self) -> int:
        """Read the status line and headers only. The body is of no use to us."""
        response = http.client.HTTPResponse(_BoundedReader(self.sock, self._deadline), method='POST')
        try:
            response.begin()
            return response.status
        finally:
            response.close()


def post_webhook(url: str, body: bytes, headers: dict[str, str]) -> int:
    """
    POST once to a client address and return the 2xx status.

    Raises UnsafeWebhookUrl or WebhookDeliveryFailed. Their messages never name an IP address, so they
    are safe to store and show.
    """
    host, port, target = _parse(url)
    deadline = time.monotonic() + TOTAL_TIMEOUT_SECONDS
    addresses = resolve_public_addresses(host, port)
    conn = _PinnedHTTPSConnection(host, port, addresses, deadline)
    try:
        conn.request('POST', target, body=body, headers={'User-Agent': USER_AGENT, 'Connection': 'close', **headers})
        status = conn.read_status()
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise WebhookDeliveryFailed(f'The client address could not be reached ({type(exc).__name__}).') from exc
    finally:
        conn.close()
    if 300 <= status < 400:
        raise WebhookDeliveryFailed('The client address answered with a redirect, which is not followed.')
    if not 200 <= status < 300:
        raise WebhookDeliveryFailed(f'The client address answered with status {status}.')
    return status
