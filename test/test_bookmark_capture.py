"""
Read Later text capture
=======================
Why this matters:

* Medium friend links (and other paywalled pages) only unlock inside the
  reader's own browser, so the local agent can summarise them only if the
  bookmarklet sends the text the reader is looking at. That text must land on
  the right bookmark, and only on one the signed-in user owns: otherwise any
  page could write text into someone else's bookmarks.
* The agent reads the text back through the API, but normal bookmark listings
  must stay small, so the text comes back only when asked for.
* The bookmarklet must keep a friend link's ?sk= and hand the text only to
  jttbh.com, never to whatever window answers.

DB access is mocked; no live database.

Run: pytest test/test_bookmark_capture.py -v --no-cov
"""
import json
from unittest.mock import MagicMock

import pytest

from app import create_app
from app.services.decorators import PERM_BOOKMARK

USER_ID = 'u-1'


def _app(monkeypatch, owned=True):
    db = MagicMock()

    def execute_one(sql, params=None):
        if 'FROM bookmark WHERE bookmarkID' in sql:
            return {'1': 1} if owned else None
        if 'FROM api_key' in sql:
            return {'id': 1, 'userID': USER_ID,
                    'permissions': json.dumps({'read': PERM_BOOKMARK, 'write': PERM_BOOKMARK})}
        if 'SELECT username FROM user' in sql:
            return {'username': 'jason'}
        if 'SELECT userID FROM user' in sql:
            return {'userID': USER_ID}
        if 'COUNT(*)' in sql:
            return {'total': 0}
        return None

    db.execute_one.side_effect = execute_one
    db.execute_query.return_value = []
    db.execute_insert.return_value = 1
    for mod in ('app.routes.bookmark', 'app.routes.api', 'app.services.api_auth'):
        monkeypatch.setattr(f'{mod}.db_manager', db)
    app = create_app()
    app.config['TESTING'] = True
    client = app.test_client()
    with client.session_transaction() as s:
        s.update(user_id=USER_ID, username='jason',
                 perm_read=PERM_BOOKMARK, perm_write=PERM_BOOKMARK, timezone='UTC')
    return client, db


def test_captured_text_is_stored_on_the_users_own_bookmark(monkeypatch):
    client, db = _app(monkeypatch)
    r = client.post('/jason/bookmark/content/post/bm-1', data={'content': '  Full article text  '})
    assert r.status_code == 200
    sql, params = db.execute_insert.call_args[0]
    assert sql.startswith('INSERT INTO bookmark_content')
    assert params == ('bm-1', 'Full article text')
    owner_check = db.execute_one.call_args_list[0][0]
    assert owner_check[1] == ('bm-1', USER_ID)


def test_text_cannot_be_written_to_a_bookmark_the_user_does_not_own(monkeypatch):
    client, db = _app(monkeypatch, owned=False)
    r = client.post('/jason/bookmark/content/post/someone-elses', data={'content': 'x'})
    assert r.status_code == 404
    db.execute_insert.assert_not_called()


def test_empty_capture_is_rejected_and_huge_capture_is_capped(monkeypatch):
    client, db = _app(monkeypatch)
    assert client.post('/jason/bookmark/content/post/bm-1', data={'content': '   '}).status_code == 400
    db.execute_insert.assert_not_called()
    client.post('/jason/bookmark/content/post/bm-1', data={'content': 'a' * 300_000})
    assert len(db.execute_insert.call_args[0][1][1]) == 200_000


@pytest.mark.parametrize('flag, wanted', [('1', True), (None, False)])
def test_api_returns_text_only_when_asked(monkeypatch, flag, wanted):
    client, db = _app(monkeypatch)
    url = '/api/v1/jason/bookmarks' + ('?include_content=1' if flag else '')
    assert client.get(url, headers={'Authorization': 'Bearer t'}).status_code == 200
    sql = db.execute_query.call_args[0][0]
    assert ('bookmark_content' in sql) is wanted


def test_bookmarklet_keeps_friend_link_and_sends_text_only_to_jttbh(monkeypatch):
    client, _ = _app(monkeypatch)
    html = client.get('/jason/bookmark/settings').get_data(as_text=True)
    assert "getEntriesByType(&#39;navigation&#39;)" in html or "getEntriesByType('navigation')" in html
    assert "e.origin===&#39;https://jttbh.com&#39;" in html or "e.origin==='https://jttbh.com'" in html
