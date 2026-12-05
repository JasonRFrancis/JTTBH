"""
Unit Tests: Todo Model
======================
Tests for TodoModel methods using mocked database calls.

All database interactions are patched via unittest.mock so that no live
database connection is required.

Run with:
    pytest test/test_todo.py -v
"""

import pytest
from datetime import date, datetime, timedelta
from unittest.mock import patch, MagicMock, call

from test.synthetic import (
    TEST_USER,
    SYNTHETIC_TODOS,
    get_synthetic_todos,
    today,
    yesterday,
    tomorrow,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def user_id():
    return TEST_USER['userID']


@pytest.fixture
def daily_todos(user_id):
    """Return synthetic daily todos for today."""
    return get_synthetic_todos(user_id=user_id, due=today, list_type='daily')


# ---------------------------------------------------------------------------
# Import guard
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def mock_db(monkeypatch):
    """
    Patch db_manager at the module level so no DB connection is attempted.
    Each test overrides the return values it needs.
    """
    mock = MagicMock()
    monkeypatch.setattr('app.services.database.db_manager', mock)
    monkeypatch.setattr('app.models.todo_model.db_manager', mock)
    return mock


# ---------------------------------------------------------------------------
# TestTodoModel
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestTodoModelCreate:
    """Tests for TodoModel.create()"""

    def test_create_returns_todo_id(self, mock_db):
        """create() should return a non-empty UUID string."""
        from app.models.todo_model import TodoModel

        mock_db.execute_insert.return_value = 42

        todo_id = TodoModel.create(
            user_id=TEST_USER['userID'],
            title='Test todo',
            due=today,
            list_type='daily',
        )

        assert isinstance(todo_id, str)
        assert len(todo_id) == 36  # UUID format
        mock_db.execute_insert.assert_called_once()

    def test_create_inserts_correct_fields(self, mock_db):
        """create() INSERT should pass title, list_type, due, and user_id."""
        from app.models.todo_model import TodoModel

        mock_db.execute_insert.return_value = 1

        TodoModel.create(
            user_id=TEST_USER['userID'],
            title='Buy groceries',
            due=today,
            list_type='daily',
        )

        args = mock_db.execute_insert.call_args
        sql, params = args[0]
        assert 'INSERT INTO todo' in sql
        assert 'Buy groceries' in params

    def test_create_with_optional_fields(self, mock_db):
        """create() should accept and store optional content and list_name."""
        from app.models.todo_model import TodoModel

        mock_db.execute_insert.return_value = 1

        TodoModel.create(
            user_id=TEST_USER['userID'],
            title='Custom list item',
            due=None,
            list_type='custom',
            list_name='Work',
            position=3,
            content='Some notes here',
        )

        args = mock_db.execute_insert.call_args
        sql, params = args[0]
        assert 'INSERT INTO todo' in sql
        assert 'Work' in params
        assert 'Some notes here' in params


@pytest.mark.unit
class TestTodoModelRead:
    """Tests for TodoModel read methods."""

    def test_get_daily_todos_returns_list(self, mock_db):
        """get_daily_todos() should return a list of dicts."""
        from app.models.todo_model import TodoModel

        mock_db.execute_query.return_value = get_synthetic_todos(due=today, list_type='daily')

        result = TodoModel.get_daily_todos(TEST_USER['userID'], today)

        assert isinstance(result, list)
        mock_db.execute_query.assert_called_once()

    def test_get_daily_todos_filters_deleted(self, mock_db):
        """get_daily_todos() SQL should filter out title=NULL rows."""
        from app.models.todo_model import TodoModel

        mock_db.execute_query.return_value = []
        TodoModel.get_daily_todos(TEST_USER['userID'], today)

        sql = mock_db.execute_query.call_args[0][0]
        assert 'title IS NOT NULL' in sql or 'title IS NOT NULL' in sql.upper().replace('ISNOT', 'IS NOT')

    def test_get_todo_by_id_returns_none_when_not_found(self, mock_db):
        """get_todo_by_id() should return None when the todo does not exist."""
        from app.models.todo_model import TodoModel

        mock_db.execute_one.return_value = None

        result = TodoModel.get_todo_by_id('nonexistent-id', TEST_USER['userID'])

        assert result is None

    def test_get_todo_by_id_returns_dict(self, mock_db):
        """get_todo_by_id() should return the first matching todo dict."""
        from app.models.todo_model import TodoModel

        expected = SYNTHETIC_TODOS[0]
        mock_db.execute_one.return_value = expected

        result = TodoModel.get_todo_by_id(expected['todoID'], TEST_USER['userID'])

        assert result is expected

    def test_search_calls_db_with_query(self, mock_db):
        """search() should pass the query string to the database."""
        from app.models.todo_model import TodoModel

        mock_db.execute_query.return_value = []
        TodoModel.search(TEST_USER['userID'], 'test query')

        call_args = mock_db.execute_query.call_args
        assert call_args is not None
        # The search term (with LIKE wildcards or passed as param) should appear
        params = call_args[0][1]
        assert any('test query' in str(p) for p in params)


@pytest.mark.unit
class TestTodoModelToggle:
    """Tests for TodoModel.toggle_complete()"""

    def test_toggle_uncompleted_todo_sets_completed(self, mock_db):
        """Toggling an incomplete todo should insert a new row with completed=now."""
        from app.models.todo_model import TodoModel

        incomplete = dict(SYNTHETIC_TODOS[0])  # todo-001, completed=None
        incomplete['completed'] = None
        mock_db.execute_one.return_value = incomplete
        mock_db.execute_insert.return_value = 1

        TodoModel.toggle_complete(incomplete['todoID'], TEST_USER['userID'])

        mock_db.execute_insert.assert_called_once()
        args = mock_db.execute_insert.call_args[0]
        sql, params = args
        # completed value should be a datetime (not None)
        completed_param = None
        for p in params:
            if isinstance(p, datetime):
                completed_param = p
                break
        assert completed_param is not None, "Expected a datetime for completed field"

    def test_toggle_completed_todo_clears_completed(self, mock_db):
        """Toggling a completed todo should insert a new row with completed=None."""
        from app.models.todo_model import TodoModel

        completed = dict(SYNTHETIC_TODOS[1])  # todo-002, completed=datetime
        completed['completed'] = datetime.now()
        mock_db.execute_one.return_value = completed
        mock_db.execute_insert.return_value = 1

        TodoModel.toggle_complete(completed['todoID'], TEST_USER['userID'])

        mock_db.execute_insert.assert_called_once()
        args = mock_db.execute_insert.call_args[0]
        sql, params = args
        # None should appear in params (the cleared completed field)
        assert None in params, "Expected None in params for cleared completed field"


@pytest.mark.unit
class TestTodoModelDelete:
    """Tests for TodoModel.delete() (soft-delete via INSERT NULL title)."""

    def test_soft_delete_inserts_null_title(self, mock_db):
        """delete() should insert a new row with title=NULL."""
        from app.models.todo_model import TodoModel

        todo = SYNTHETIC_TODOS[0]
        mock_db.execute_one.return_value = todo
        mock_db.execute_insert.return_value = 1

        TodoModel.delete(todo['todoID'], TEST_USER['userID'])

        mock_db.execute_insert.assert_called_once()
        args = mock_db.execute_insert.call_args[0]
        sql, params = args
        assert None in params, "Expected None (NULL title) in INSERT params"
        assert 'INSERT INTO todo' in sql


@pytest.mark.unit
class TestTodoModelCarryOver:
    """
    Undone daily todos from earlier days roll onto today when the page loads.

    The 2026-11-08 "Todo updates" commit replaced the old push-forward to
    Someday Soon with migrate_to_today(); these tests encode that newer
    decision (annoyances.md still describes the Someday Soon behaviour).
    """

    def test_only_incomplete_live_daily_todos_before_today_are_selected(self, mock_db):
        from app.models.todo_model import TodoModel

        mock_db.execute_query.return_value = []
        TodoModel.migrate_to_today(TEST_USER['userID'], today)

        sql, params = mock_db.execute_query.call_args[0]
        assert params == (TEST_USER['userID'], today)
        assert "list_type = 'daily'" in sql
        assert 'due < %s' in sql            # today's own items are left alone
        assert 'completed IS NULL' in sql   # done items stay on their day
        assert 'title IS NOT NULL' in sql   # soft-deleted items stay deleted

    def test_each_carry_over_is_moved_onto_today(self, mock_db):
        from app.models.todo_model import TodoModel

        mock_db.execute_query.return_value = [{'todoID': 'a'}, {'todoID': 'b'}]
        with patch.object(TodoModel, 'move') as move:
            count = TodoModel.migrate_to_today(TEST_USER['userID'], today)

        assert count == 2
        move.assert_has_calls([
            call('a', TEST_USER['userID'], new_due=today),
            call('b', TEST_USER['userID'], new_due=today),
        ])


class TestTodoModelReorder:
    """Tests for TodoModel.reorder()"""

    def test_reorder_calls_update_for_each_item(self, mock_db):
        """reorder() should update positions for each todo in the list."""
        from app.models.todo_model import TodoModel

        mock_db.execute_insert.return_value = 1

        todo_ids = ['todo-001', 'todo-002', 'todo-003']
        positions = [0, 1, 2]

        TodoModel.reorder(TEST_USER['userID'], todo_ids, positions)

        # Should have called execute_insert or execute_update at least len(todo_ids) times
        total_calls = mock_db.execute_insert.call_count + mock_db.execute_update.call_count
        assert total_calls >= len(todo_ids)
