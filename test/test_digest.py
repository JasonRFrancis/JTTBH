"""
Daily digest
============
Why this matters:

* The digest summarises email and saved links, so its body can carry text an
  outside sender wrote. Raw HTML or a javascript: link in it must never reach
  the page as live markup, or one crafted email could run script on jttbh.com.
* The local agent's API key is granted only the bits it needs. A key without
  the digest bit must not read or write digests, and the agent must not be
  able to post a digest with no date, title or body.
* Posting the same date twice is how the agent re-runs a night; the page must
  show the newer one.

DB access is mocked; no live database.

Run: pytest test/test_digest.py -v --no-cov
"""
import json
from datetime import date
from unittest.mock import MagicMock

import pytest

from app import create_app
from app.models.digest_model import render_safe
from app.services.decorators import PERM_DIGEST, PERM_PROJECT

USER_ID = 'u-1'
H = {'Authorization': 'Bearer test'}


# -- rendering --------------------------------------------------------------

def test_raw_html_from_an_email_is_escaped():
    html = str(render_safe('Hi <script>alert(1)</script> <img src=x onerror=alert(1)>'))
    assert '<script>' not in html and '<img' not in html
    assert '&lt;script&gt;' in html


def test_javascript_links_lose_their_href_but_normal_links_survive():
    html = str(render_safe('[bad](javascript:alert(1)) [good](https://jttbh.com) [mail](mailto:a@b.c)'))
    assert 'javascript:' not in html
    assert 'href="https://jttbh.com"' in html
    assert 'href="mailto:a@b.c"' in html


def test_markdown_still_renders():
    html = str(render_safe('## Today\n\n- **Reply** to Sam'))
    assert '<h2>Today</h2>' in html and '<strong>Reply</strong>' in html


# -- API --------------------------------------------------------------------

def _client(monkeypatch, perms):
    db = MagicMock()

    def execute_one(sql, params=None):
        if 'FROM api_key' in sql:
            return {'id': 1, 'userID': USER_ID, 'permissions': json.dumps(perms)}
        if 'SELECT username FROM user' in sql:
            return {'username': 'jason'}
        if 'SELECT userID FROM user' in sql:
            return {'userID': USER_ID}
        return None

    db.execute_one.side_effect = execute_one
    db.execute_query.return_value = []
    db.execute_insert.return_value = 1
    for mod in ('app.services.api_auth', 'app.routes.api', 'app.models.digest_model'):
        monkeypatch.setattr(f'{mod}.db_manager', db)
    app = create_app()
    app.config['TESTING'] = True
    return app.test_client(), db


@pytest.mark.parametrize('method', ['get', 'post'])
def test_key_without_digest_bit_is_refused(monkeypatch, method):
    client, db = _client(monkeypatch, {'read': PERM_PROJECT, 'write': PERM_PROJECT})
    r = getattr(client, method)('/api/v1/jason/digests', headers=H,
                                json={'date': '2026-12-05', 'title': 't', 'body': 'b'})
    assert r.status_code == 403
    db.execute_insert.assert_not_called()


@pytest.mark.parametrize('payload', [
    {'title': 't', 'body': 'b'},
    {'date': 'Dec 5', 'title': 't', 'body': 'b'},
    {'date': '2026-12-05', 'title': '', 'body': 'b'},
    {'date': '2026-12-05', 'title': 't', 'body': '  '},
])
def test_incomplete_digest_is_rejected(monkeypatch, payload):
    client, db = _client(monkeypatch, {'read': PERM_DIGEST, 'write': PERM_DIGEST})
    r = client.post('/api/v1/jason/digests', headers=H, json=payload)
    assert r.status_code == 400
    db.execute_insert.assert_not_called()


def test_post_inserts_a_new_row_for_that_date(monkeypatch):
    client, db = _client(monkeypatch, {'read': PERM_DIGEST, 'write': PERM_DIGEST})
    r = client.post('/api/v1/jason/digests', headers=H,
                    json={'date': '2026-12-05', 'title': 'Saturday', 'body': '## Today'})
    assert r.status_code == 201
    sql, params = db.execute_insert.call_args[0]
    assert sql.startswith('INSERT INTO digest')
    assert params[:4] == (USER_ID, date(2026, 12, 5), 'Saturday', '## Today')


def test_current_digest_is_the_latest_row_for_the_day():
    from app.models import digest_model
    assert 'MAX(d2.id)' in digest_model._CURRENT
    assert 'd2.digest_date = d.digest_date' in digest_model._CURRENT
    assert 'title IS NOT NULL' in digest_model._CURRENT
