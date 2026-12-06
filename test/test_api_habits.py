"""
API habits (read-only)
======================
Why this matters: the overnight digest gently nudges Jason about habits. It must only
see habits scheduled for that day (a Mon/Wed habit isn't "missed" on Tuesday), must
report done/not-done truthfully, and a key without the habit bit must not read them.

DB access is mocked; no live database.

Run: pytest test/test_api_habits.py -v
"""
import json
from unittest.mock import MagicMock

import pytest

from app import create_app
from app.services.decorators import PERM_HABIT, PERM_DIGEST

USER_ID = 'u-1'
H = {'Authorization': 'Bearer test'}

GRID = [
    {'position': 0, 'habitID': 'walk', 'name': 'Walk', 'completed': 1, 'applies': True, 'streak': 4},
    {'position': 1, 'habitID': 'read', 'name': 'Read', 'completed': None, 'applies': True, 'streak': 0},
    {'position': 2, 'habitID': 'gym', 'name': 'Gym', 'completed': None, 'applies': False, 'streak': 2},
    {'position': 3, 'habitID': None, 'name': None, 'completed': None, 'applies': False},
]


def make_client(monkeypatch, read_bits):
    db = MagicMock()

    def execute_one(sql, params=None):
        if 'FROM api_key' in sql:
            return {'id': 1, 'userID': USER_ID, 'permissions': json.dumps({'read': read_bits, 'write': 0})}
        if 'SELECT username FROM user' in sql:
            return {'username': 'jason'}
        if 'SELECT userID FROM user' in sql:
            return {'userID': USER_ID}
        return None

    db.execute_one.side_effect = execute_one
    for mod in ('app.services.api_auth', 'app.routes.api'):
        monkeypatch.setattr(f'{mod}.db_manager', db)
    calls = []

    def fake_grid(user_id, d):
        calls.append((user_id, d))
        return [dict(c) for c in GRID]

    monkeypatch.setattr('app.routes.api.HabitModel.get_grid_with_streaks', staticmethod(fake_grid))
    app = create_app()
    app.config['TESTING'] = True
    return app.test_client(), calls


def test_only_scheduled_habits_with_truthful_status(monkeypatch):
    client, calls = make_client(monkeypatch, PERM_HABIT)
    r = client.get('/api/v1/jason/habits?date=2026-12-05', headers=H)
    assert r.status_code == 200
    data = r.get_json()['data']
    assert data['date'] == '2026-12-05'
    assert data['habits'] == [
        {'habitID': 'walk', 'name': 'Walk', 'completed': True, 'streak': 4},
        {'habitID': 'read', 'name': 'Read', 'completed': False, 'streak': 0},
    ]
    assert str(calls[0][1]) == '2026-12-05'


def test_key_without_habit_bit_is_refused(monkeypatch):
    client, calls = make_client(monkeypatch, PERM_DIGEST)
    assert client.get('/api/v1/jason/habits', headers=H).status_code == 403
    assert calls == []


def test_bad_date_rejected(monkeypatch):
    client, _ = make_client(monkeypatch, PERM_HABIT)
    assert client.get('/api/v1/jason/habits?date=yesterday', headers=H).status_code == 400
