"""
Security hardening
==================
Why this matters:
- The request log stores every query string and POST body. The bookmarklet posts
  its token as a form field and /auth/agent-login takes ?token=, so unredacted
  logs hold working credentials that anyone with database read access could reuse.
- The recipe importer and podcast reader fetch URLs a user types. Without a check,
  the server can be made to request its own network (cloud metadata, MySQL).
- Admin-authored SVG icons are served from our origin; a script inside one must
  not run with the user's session.

DB access is mocked; DNS is mocked; no network.

Run: pytest test/test_security.py -v
"""
import socket
from unittest.mock import MagicMock

import pytest

from app import _redact, create_app
from app.services import url_guard


# ---------------------------------------------------------------------------
# Log redaction
# ---------------------------------------------------------------------------

def test_redact_hides_credentials_but_keeps_other_fields():
    out = _redact({'token': 'abc', 'api_key': 'k', 'url': 'https://x', 'title': 'T'})
    assert out['token'] == '[redacted]'
    assert out['api_key'] == '[redacted]'
    assert out['url'] == 'https://x'      # useful context must survive
    assert out['title'] == 'T'


# ---------------------------------------------------------------------------
# SSRF guard
# ---------------------------------------------------------------------------

def _resolve_to(monkeypatch, ip):
    monkeypatch.setattr(url_guard.socket, 'getaddrinfo',
                        lambda host, port: [(socket.AF_INET, 0, 0, '', (ip, 0))])


@pytest.mark.parametrize('ip', ['127.0.0.1', '10.0.0.5', '169.254.169.254', '192.168.1.1', '::1'])
def test_internal_addresses_are_refused(monkeypatch, ip):
    _resolve_to(monkeypatch, ip)
    with pytest.raises(url_guard.UnsafeURLError):
        url_guard.check_public_url('http://example.com/feed')


def test_non_http_schemes_are_refused():
    with pytest.raises(url_guard.UnsafeURLError):
        url_guard.check_public_url('file:///etc/passwd')


def test_public_address_is_allowed(monkeypatch):
    _resolve_to(monkeypatch, '93.184.216.34')
    url_guard.check_public_url('https://example.com/recipe')   # no raise


def test_redirect_into_private_network_is_refused(monkeypatch):
    """A public page that 302s to the metadata service must not be followed."""
    ips = {'example.com': '93.184.216.34', '169.254.169.254': '169.254.169.254'}
    monkeypatch.setattr(url_guard.socket, 'getaddrinfo',
                        lambda host, port: [(socket.AF_INET, 0, 0, '', (ips[host], 0))])
    hop = MagicMock(is_redirect=True, headers={'Location': 'http://169.254.169.254/latest'})
    get = MagicMock(return_value=hop)
    monkeypatch.setattr(url_guard.requests, 'get', get)
    with pytest.raises(url_guard.UnsafeURLError):
        url_guard.safe_get('https://example.com/recipe')
    assert get.call_count == 1   # the internal hop was never requested


# ---------------------------------------------------------------------------
# Response headers
# ---------------------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    db = MagicMock()
    db.execute_one.return_value = {'svg': '<svg><script>alert(1)</script></svg>'}
    monkeypatch.setattr('app.services.database.db_manager', db)
    app = create_app()
    app.config['TESTING'] = True
    return app.test_client()


def test_icon_svg_cannot_run_scripts(client):
    r = client.get('/icon/abc.svg')
    assert r.status_code == 200
    assert "default-src 'none'" in r.headers['Content-Security-Policy']


def test_baseline_security_headers(client):
    r = client.get('/privacy')
    assert r.headers['X-Content-Type-Options'] == 'nosniff'
    assert r.headers['X-Frame-Options'] == 'SAMEORIGIN'
    assert r.headers['Referrer-Policy'] == 'strict-origin-when-cross-origin'


# ---------------------------------------------------------------------------
# Shared-list Markdown
# ---------------------------------------------------------------------------

def test_shared_list_titles_render_markdown_but_not_html():
    """
    Shared-list items are written by other members. Titles used to go through
    marked.js into innerHTML unsanitised, so one member could run script in
    another's session. They are now rendered on the server with HTML escaped.
    """
    app = create_app()
    with app.test_request_context():
        f = app.jinja_env.filters['markdown_inline']
        html = str(f('**Buy** milk <img src=x onerror=alert(1)> [x](javascript:alert(1))'))
    assert '<strong>Buy</strong>' in html
    assert '<img' not in html
    assert 'javascript:' not in html
    assert not html.startswith('<p>')
