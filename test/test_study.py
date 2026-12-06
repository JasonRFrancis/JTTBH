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
