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


# -- dashboard summary --------------------------------------------------------
# Why: the dashboard shows only the short "## Summary" section the agent writes
# into the digest. It must stop at the next section (or the dashboard shows the
# whole digest), show only *today's* digest (yesterday's would read as current),
# and be hidden from users without the digest bit.

from app.models.digest_model import summary_of, SUMMARY_MAX

BODY = '# Sunday\n\n## Summary\n- Reply to Sam\n- Gwen: 1 missing\n\n## Next actions\n- Long list\n'


def test_summary_is_only_the_summary_section():
    assert summary_of(BODY) == '- Reply to Sam\n- Gwen: 1 missing'


def test_summary_heading_is_case_insensitive_and_can_be_last():
    assert summary_of('## Next actions\n- a\n\n## SUMMARY\nAll quiet.\n') == 'All quiet.'


def test_no_summary_section_means_no_summary():
    assert summary_of('## Next actions\n- a\n') is None
    assert summary_of('## Summary of receipts\n- a\n') is None   # a different section
    assert summary_of('## Summary\n\n## Next\n- a') is None       # empty section


def test_summary_subheadings_stay_inside_it():
    assert summary_of('## Summary\n### Kids\n- ok\n## Next\n') == '### Kids\n- ok'


def test_runaway_summary_is_capped():
    assert len(summary_of('## Summary\n' + 'x' * (SUMMARY_MAX + 99))) == SUMMARY_MAX


def _dash(monkeypatch, digest):
    from app.routes import dashboard as dash
    calls = []
    monkeypatch.setattr(dash, 'user_today', lambda: date(2026, 12, 7))

    def fake_get(uid, d):
        calls.append(d)
        return digest
    monkeypatch.setattr(dash.DigestModel, 'get', staticmethod(fake_get))
    return dash, calls


def test_dashboard_reads_todays_summary_only(monkeypatch):
    dash, calls = _dash(monkeypatch, {'body': BODY})
    data = dash._gather_dashboard_data(USER_ID, PERM_DIGEST)
    assert calls == [date(2026, 12, 7)]
    assert data['digest_summary'] == '- Reply to Sam\n- Gwen: 1 missing'


def test_dashboard_hides_summary_without_digest_bit(monkeypatch):
    dash, calls = _dash(monkeypatch, {'body': BODY})
    data = dash._gather_dashboard_data(USER_ID, 0)
    assert calls == [] and data['digest_summary'] is None


def test_dashboard_no_widget_without_todays_digest(monkeypatch):
    dash, _ = _dash(monkeypatch, None)
    assert dash._gather_dashboard_data(USER_ID, PERM_DIGEST)['digest_summary'] is None
