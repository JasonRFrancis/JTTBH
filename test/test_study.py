"""
Unit Tests: Study subscriptions
===============================
Deleting a collection soft-deletes it (a new row with name NULL) but leaves
study_subscription rows in place. Those subscriptions must not reach the
study page, the dashboard or the podcast feed, which all read
get_user_subscriptions().

Run with:
    pytest test/test_study.py -v
"""

import pytest
from unittest.mock import MagicMock


@pytest.fixture(autouse=True)
def mock_db(monkeypatch):
    mock = MagicMock()
    monkeypatch.setattr('app.services.database.db_manager', mock)
    monkeypatch.setattr('app.models.study_model.db_manager', mock)
    return mock


class TestSubscriptionsHideDeletedCollections:

    def _sql(self, mock_db):
        from app.models.study_model import StudyModel
        mock_db.execute_query.return_value = []
        StudyModel.get_user_subscriptions('u1')
        sql, params = mock_db.execute_query.call_args[0]
        assert params == ('u1',)
        return ' '.join(sql.split())

    def test_join_only_matches_live_latest_collection_row(self, mock_db):
        sql = self._sql(mock_db)
        assert 'sc.name IS NOT NULL' in sql

    def test_subscriptions_to_deleted_collections_are_dropped(self, mock_db):
        # Without this filter the LEFT JOIN keeps the subscription with a
        # NULL collection, so a deleted collection still feeds the study
        # list and the podcast feed.
        sql = self._sql(mock_db)
        assert 'sub.collectionID IS NULL OR sc.collectionID IS NOT NULL' in sql


class TestDashboardMatchesStudyPage:
    """The dashboard widget must list the same items as the study page,
    including author subscriptions, which have no collectionID."""

    def test_author_subscription_sources_reach_dashboard(self, monkeypatch):
        from app.routes import dashboard
        from app.models.study_model import StudyModel
        author_sub = {'subscriptionID': 's1', 'collectionID': None,
                      'filter_author': 'Zed'}
        item = {'sourceID': 'src1'}
        monkeypatch.setattr(dashboard, 'user_today', lambda: None)
        monkeypatch.setattr(StudyModel, 'get_user_subscriptions', lambda u: [author_sub])
        monkeypatch.setattr(StudyModel, 'get_completions_for_date', lambda u, d: set())
        monkeypatch.setattr(StudyModel, 'calculate_streak', lambda u, d: 0)
        monkeypatch.setattr(StudyModel, 'get_sources_by_authors',
                            lambda authors: [item] if authors == ['Zed'] else [])
        monkeypatch.setattr(StudyModel, 'sources_for_date',
                            lambda sub, sources, d, u: sources)

        summary = dashboard._get_study_summary('u1')

        assert summary['total'] == 1
        assert summary['sources'][0]['sourceID'] == 'src1'


class TestRepeatRestartsFromBeginning:
    """A subscription may start partway through its set ("Start from").
    That position only sets where the first pass begins: once the set is
    exhausted and repeat is on, the rotation must wrap to the true first
    item, not back to the start position. Otherwise the items before the
    start position are never studied."""

    SOURCES = [{'sourceID': f's{i}'} for i in range(5)]

    def _ids(self, sub, day):
        from datetime import date, timedelta
        from app.models.study_model import StudyModel
        start = date(2026, 1, 1)
        sub = {'mode': 'rate', 'start_date': start, 'per_day': 1,
               'repeat': 1, **sub}
        items = StudyModel.sources_for_date(sub, self.SOURCES,
                                            start + timedelta(days=day))
        return [s['sourceID'] for s in items]

    def test_first_pass_begins_at_start_position(self):
        assert self._ids({'start_offset': 3}, 0) == ['s3']
        assert self._ids({'start_offset': 3}, 1) == ['s4']

    def test_repeat_wraps_to_true_beginning(self):
        days = [self._ids({'start_offset': 3}, d)[0] for d in range(7)]
        assert days == ['s3', 's4', 's0', 's1', 's2', 's3', 's4']

    def test_items_before_start_position_are_reached(self):
        seen = {self._ids({'start_offset': 3}, d)[0] for d in range(5)}
        assert seen == {f's{i}' for i in range(5)}

    def test_multiple_per_day_wraps_to_true_beginning(self):
        assert self._ids({'start_offset': 3, 'per_day': 2}, 1) == ['s0', 's1']

    def test_alternating_days_wrap_to_true_beginning(self):
        # Every other day: items on days 0, 2, 4 → s4, s0, s1
        sub = {'start_offset': 4, 'per_day': -2}
        assert [self._ids(sub, d) for d in (0, 1, 2, 4)] == \
            [['s4'], [], ['s0'], ['s1']]

    def test_without_repeat_it_stops_at_the_end(self):
        sub = {'start_offset': 3, 'repeat': 0}
        assert [self._ids(sub, d) for d in range(3)] == [['s3'], ['s4'], []]

    def test_limit_bounds_the_rotation_not_the_first_pass(self):
        # Limit to the first 4 items, start at the third: s2, s3, then
        # back to s0. s4 is outside the limit and never appears.
        sub = {'start_offset': 2, 'limit_count': 4}
        assert [self._ids(sub, d)[0] for d in range(5)] == \
            ['s2', 's3', 's0', 's1', 's2']

    def test_start_position_past_the_end_yields_nothing(self):
        assert self._ids({'start_offset': 9}, 0) == []
