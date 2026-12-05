"""
Outbound fetches of user-supplied URLs.

The recipe importer and the podcast feed reader fetch whatever URL a user
types. Without a check, a URL such as http://169.254.169.254/ (the cloud
metadata service) or http://127.0.0.1:3306/ makes the server request its own
internal network on the user's behalf (SSRF). ``safe_get`` refuses any URL
whose host resolves to a private, loopback, link-local or reserved address,
and re-checks every redirect hop, because a public URL can redirect inward.
"""

import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import requests

MAX_REDIRECTS = 5


class UnsafeURLError(ValueError):
    """Raised when a URL points at a non-public address."""


def check_public_url(url: str) -> None:
    """Raise UnsafeURLError unless *url* is http(s) to a public address."""
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise UnsafeURLError('Only http and https URLs can be fetched.')
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or None)
    except socket.gaierror as exc:
        raise UnsafeURLError(f'Could not resolve {parsed.hostname}.') from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise UnsafeURLError('That address is not on the public internet.')


def safe_get(url: str, **kwargs) -> requests.Response:
    """``requests.get`` that refuses non-public hosts on every redirect hop."""
    kwargs['allow_redirects'] = False
    for _ in range(MAX_REDIRECTS + 1):
        check_public_url(url)
        r = requests.get(url, **kwargs)
        if not r.is_redirect:
            return r
        url = urljoin(url, r.headers['Location'])
    raise UnsafeURLError('Too many redirects.')
