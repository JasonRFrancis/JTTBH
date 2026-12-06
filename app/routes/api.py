"""
Hermes Agent REST API — /api/v1
================================
RESTful endpoints consumed by the Hermes Agent (and any future programmatic
client). All routes except /ping require a valid API key:
    Authorization: Bearer <key>

Endpoints
---------
GET  /api/v1/ping
GET  /api/v1/<username>/todos?date=YYYY-MM-DD
POST /api/v1/<username>/todos
POST /api/v1/<username>/todos/<todo_id>/complete
GET  /api/v1/<username>/habits?date=YYYY-MM-DD   (habits scheduled that day: done?, streak)
GET  /api/v1/<username>/bookmarks?read_later=1&tag=recipe&include_read=1&include_content=1&limit=50&offset=0
POST /api/v1/<username>/bookmarks
POST /api/v1/<username>/bookmarks/<bookmark_id>/archive
DELETE /api/v1/<username>/bookmarks/<bookmark_id>
GET  /api/v1/<username>/recipes
GET  /api/v1/<username>/fitness
POST /api/v1/<username>/recipes
PUT  /api/v1/<username>/recipes/<recipe_id>
GET  /api/v1/<username>/projects
GET  /api/v1/<username>/projects/<project_id>
POST /api/v1/<username>/projects/<project_id>/status
GET  /api/v1/<username>/projects/<project_id>/messages?since=<id>
POST /api/v1/<username>/projects/<project_id>/messages
POST /api/v1/<username>/projects/<project_id>/tasks
POST /api/v1/<username>/projects/<project_id>/tasks/<task_id>
DELETE /api/v1/<username>/projects/<project_id>/tasks/<task_id>
GET  /api/v1/<username>/food/<barcode>
GET  /api/v1/<username>/meals?date=YYYY-MM-DD
POST /api/v1/<username>/meals
POST /api/v1/<username>/meals/<meal_id>/items
GET  /api/v1/<username>/digests?date=YYYY-MM-DD   (latest when date is omitted)
POST /api/v1/<username>/digests   {date, title, body}  (same date again replaces it)

Response envelope
-----------------
Success: {"data": ..., "error": null}
Error:   {"error": "message"}
"""

import json
import uuid
from datetime import date, datetime
from decimal import Decimal

from flask import Blueprint, Response, jsonify, request, g

from app.services.api_auth import api_key_required
from app.services.database import db_manager
from app.services.decorators import PERM_TODO, PERM_HABIT, PERM_BOOKMARK, PERM_RECIPE, PERM_PROJECT, PERM_FITNESS, PERM_MEAL, PERM_DIGEST
from app.models.digest_model import DigestModel
from app.models.habit_model import HabitModel
from app.models.meal_model import FoodModel, MealModel
from app.models.recipe_model import RecipeModel
from app.models.todo_model import TodoModel
from app.models.project_model import ProjectModel, AGENT_KINDS, VALID_STATUS

api_bp = Blueprint('api', __name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ok(data):
    return jsonify({'data': data, 'error': None})


def _err(message, status=400):
    return jsonify({'error': message}), status


def _get_user_id(username: str) -> str | None:
    row = db_manager.execute_one(
        'SELECT userID FROM user WHERE username = %s',
        (username,),
    )
    return row['userID'] if row else None


def _require_read(perm_bit: int):
    """Return an error response if the key lacks a read permission bit, else None."""
    if not (g.api_perm_read & perm_bit):
        return _err('Read permission denied', 403)
    return None


def _require_write(perm_bit: int):
    """Return an error response if the key lacks a write permission bit, else None."""
    if not (g.api_perm_write & perm_bit):
        return _err('Write permission denied', 403)
    return None


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@api_bp.route('/ping')
def ping():
    return _ok({'status': 'ok', 'timestamp': datetime.utcnow().isoformat() + 'Z'})


# ---------------------------------------------------------------------------
# Todos
# ---------------------------------------------------------------------------

@api_bp.route('/<username>/todos', methods=['GET'])
@api_key_required
def get_todos(username):
    err = _require_read(PERM_TODO)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    date_str = request.args.get('date', date.today().isoformat())
    try:
        for_date = date.fromisoformat(date_str)
    except ValueError:
        return _err('Invalid date — use YYYY-MM-DD')

    todos = TodoModel.get_daily_todos(user_id, for_date)
    # Serialize date/datetime fields
    for t in todos:
        if isinstance(t.get('due'), date):
            t['due'] = t['due'].isoformat()
        if isinstance(t.get('added'), date):
            t['added'] = t['added'].isoformat()
        if isinstance(t.get('completed'), datetime):
            t['completed'] = t['completed'].isoformat()

    return _ok({'date': date_str, 'todos': todos})


@api_bp.route('/<username>/habits', methods=['GET'])
@api_key_required
def get_habits(username):
    """Read-only: the habits scheduled for a date, whether each was done, and its streak."""
    err = _require_read(PERM_HABIT)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    date_str = request.args.get('date', date.today().isoformat())
    try:
        for_date = date.fromisoformat(date_str)
    except ValueError:
        return _err('Invalid date — use YYYY-MM-DD')

    grid = HabitModel.get_grid_with_streaks(user_id, for_date)
    habits = [
        {'habitID': c['habitID'], 'name': c['name'],
         'completed': c['completed'] == 1, 'streak': c.get('streak', 0)}
        for c in grid if c['habitID'] and c['applies']
    ]
    return _ok({'date': date_str, 'habits': habits})


@api_bp.route('/<username>/todos', methods=['POST'])
@api_key_required
def create_todo(username):
    err = _require_write(PERM_TODO)
    if err:
        return err

    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    body = request.get_json(silent=True) or {}
    title = (body.get('title') or '').strip()
    if not title:
        return _err('title is required')

    due_str   = body.get('due')
    list_type = body.get('list_type', 'daily')
    list_name = body.get('list_name') or None
    content   = body.get('content') or None

    due = None
    if due_str:
        try:
            due = date.fromisoformat(due_str)
        except ValueError:
            return _err('Invalid due date — use YYYY-MM-DD')

    if list_type == 'daily' and due is None:
        due = date.today()

    todo_id = TodoModel.create(
        user_id=user_id,
        title=title,
        due=due,
        list_type=list_type,
        list_name=list_name,
        content=content,
    )
    return _ok({'todo_id': todo_id}), 201


@api_bp.route('/<username>/todos/<todo_id>/complete', methods=['POST'])
@api_key_required
def complete_todo(username, todo_id):
    err = _require_write(PERM_TODO)
    if err:
        return err

    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    todo = TodoModel.get_todo_by_id(todo_id, user_id)
    if not todo:
        return _err('Todo not found', 404)

    TodoModel.toggle_complete(todo_id, user_id)
    updated = TodoModel.get_todo_by_id(todo_id, user_id)
    completed_val = updated.get('completed')
    if isinstance(completed_val, datetime):
        completed_val = completed_val.isoformat()

    return _ok({'todo_id': todo_id, 'completed': completed_val})


# ---------------------------------------------------------------------------
# Bookmarks
# ---------------------------------------------------------------------------

@api_bp.route('/<username>/bookmarks', methods=['GET'])
@api_key_required
def get_bookmarks(username):
    err = _require_read(PERM_BOOKMARK)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    conditions = ['b.userID = %s']
    params = [user_id]
    if request.args.get('include_read') != '1':
        conditions.append('b.`read` = 0')

    if request.args.get('read_later') == '1':
        conditions.append('b.read_later = 1')

    tag = request.args.get('tag', '').strip()
    if tag:
        conditions.append('FIND_IN_SET(%s, REPLACE(b.tags, ", ", ","))')
        params.append(tag)

    try:
        limit  = max(1, min(200, int(request.args.get('limit',  50))))
        offset = max(0, int(request.args.get('offset', 0)))
    except ValueError:
        return _err('limit and offset must be integers')

    where = ' AND '.join(conditions)

    # Total count
    count_row = db_manager.execute_one(
        f'SELECT COUNT(*) AS total FROM bookmark b WHERE {where}',
        tuple(params),
    )
    total = count_row['total'] if count_row else 0

    rows = db_manager.execute_query(
        f'SELECT b.bookmarkID, b.url, b.title, b.description, b.tags, '
        f'b.notes, b.summary, b.read_later, b.created'
        + (', (SELECT bc.content_text FROM bookmark_content bc WHERE bc.bookmarkID = b.bookmarkID '
           'ORDER BY bc.id DESC LIMIT 1) AS content' if request.args.get('include_content') == '1' else '')
        + ' '
        f'FROM bookmark b WHERE {where} ORDER BY b.created DESC '
        f'LIMIT %s OFFSET %s',
        tuple(params) + (limit, offset),
    )

    for r in rows:
        if isinstance(r.get('created'), datetime):
            r['created'] = r['created'].isoformat()

    return _ok({'bookmarks': rows, 'total': total, 'limit': limit, 'offset': offset})


@api_bp.route('/<username>/bookmarks', methods=['POST'])
@api_key_required
def create_bookmark(username):
    err = _require_write(PERM_BOOKMARK)
    if err:
        return err

    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    body = request.get_json(silent=True) or {}
    url  = (body.get('url') or '').strip()
    if not url:
        return _err('url is required')

    title       = (body.get('title') or '').strip() or url
    description = (body.get('description') or '').strip() or None
    tags        = (body.get('tags') or '').strip() or None
    notes       = (body.get('notes') or '').strip() or None
    read_later  = 1 if body.get('read_later') else 0

    bookmark_id = str(uuid.uuid4())
    db_manager.execute_insert(
        '''INSERT INTO bookmark
               (bookmarkID, userID, url, title, description, tags, notes,
                read_later, `read`, created, created_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 0, NOW(), %s)''',
        (bookmark_id, user_id, url, title, description, tags, notes, read_later, user_id),
    )
    return _ok({'bookmark_id': bookmark_id}), 201


@api_bp.route('/<username>/bookmarks/<bookmark_id>/summary', methods=['PUT'])
@api_key_required
def set_bookmark_summary(username, bookmark_id):
    err = _require_write(PERM_BOOKMARK)
    if err:
        return err

    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    body = request.get_json(silent=True) or {}
    content = (body.get('content') or '').strip()
    if not content:
        return _err('content is required')

    affected = db_manager.execute_update(
        'UPDATE bookmark SET summary = %s WHERE bookmarkID = %s AND userID = %s',
        (content, bookmark_id, user_id),
    )
    if not affected:
        return _err('Bookmark not found', 404)

    return _ok({'bookmark_id': bookmark_id, 'saved': True})


@api_bp.route('/<username>/bookmarks/<bookmark_id>/archive', methods=['POST'])
@api_key_required
def archive_bookmark(username, bookmark_id):
    err = _require_write(PERM_BOOKMARK)
    if err:
        return err

    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    affected = db_manager.execute_update(
        'UPDATE bookmark SET `read` = 1 WHERE bookmarkID = %s AND userID = %s',
        (bookmark_id, user_id),
    )
    if not affected:
        return _err('Bookmark not found', 404)

    return _ok({'bookmark_id': bookmark_id, 'archived': True})


@api_bp.route('/<username>/bookmarks/<bookmark_id>', methods=['DELETE'])
@api_key_required
def delete_bookmark(username, bookmark_id):
    err = _require_write(PERM_BOOKMARK)
    if err:
        return err

    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    affected = db_manager.execute_update(
        'DELETE FROM bookmark WHERE bookmarkID = %s AND userID = %s',
        (bookmark_id, user_id),
    )
    if not affected:
        return _err('Bookmark not found', 404)

    return _ok({'bookmark_id': bookmark_id, 'deleted': True})


# ---------------------------------------------------------------------------
# Recipes
# ---------------------------------------------------------------------------

@api_bp.route('/<username>/recipes', methods=['GET'])
@api_key_required
def get_recipes(username):
    err = _require_read(PERM_RECIPE)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    # Current version of each recipe only (the table is insert-only), archived
    # ones included so a client can tell "archived" from "never seen".
    rows = RecipeModel.get_all_recipes(user_id)
    for r in rows:
        if isinstance(r.get('created'), datetime):
            r['created'] = r['created'].isoformat()
        # Parse stored JSON lists
        for field in ('ingredients', 'directions'):
            if r.get(field):
                try:
                    r[field] = json.loads(r[field])
                except (json.JSONDecodeError, TypeError):
                    pass
    return _ok({'recipes': rows})


@api_bp.route('/<username>/recipes', methods=['POST'])
@api_key_required
def create_recipe(username):
    err = _require_write(PERM_RECIPE)
    if err:
        return err

    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    body = request.get_json(silent=True) or {}
    title = (body.get('title') or '').strip()
    if not title:
        return _err('title is required')

    recipe_id = str(uuid.uuid4())
    ingredients = json.dumps(body.get('ingredients') or [])
    directions  = json.dumps(body.get('directions') or [])

    db_manager.execute_insert(
        '''INSERT INTO recipe
               (recipeID, userID, title, source, type, servings,
                prep_time, cook_time, ingredients, directions, notes,
                position, created, created_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0, NOW(), %s)''',
        (
            recipe_id, user_id, title,
            body.get('source') or None,
            body.get('type') or None,
            body.get('servings') or None,
            body.get('prep_time') or None,
            body.get('cook_time') or None,
            ingredients, directions,
            body.get('notes') or None,
            user_id,
        ),
    )
    return _ok({'recipe_id': recipe_id}), 201


_RECIPE_TEXT_FIELDS = ('title', 'source', 'type', 'servings', 'prep_time', 'cook_time', 'notes')


@api_bp.route('/<username>/recipes/<recipe_id>', methods=['PUT'])
@api_key_required
def update_recipe(username, recipe_id):
    """Partial update: fields omitted from the body keep their current value.

    The recipe table is insert-only, so this writes a new version row with the
    same recipeID; favorite / want_to_try / position carry over unchanged.
    """
    err = _require_write(PERM_RECIPE)
    if err:
        return err

    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    current = RecipeModel.get_recipe(recipe_id, user_id)
    if not current:
        return _err('Recipe not found', 404)

    body = request.get_json(silent=True) or {}
    for field in ('ingredients', 'directions'):
        if field in body and not isinstance(body[field], list):
            return _err(f'{field} must be a list')
    if 'title' in body and not (body['title'] or '').strip():
        return _err('title cannot be blank')

    data = {
        **{f: current.get(f) for f in _RECIPE_TEXT_FIELDS},
        'ingredients': current['ingredients_list'],
        'directions': current['directions_list'],
        'position': current.get('position'),
        'favorite': current.get('favorite'),
        'want_to_try': current.get('want_to_try'),
        'archived': current.get('archived'),
    }
    for f in _RECIPE_TEXT_FIELDS + ('ingredients', 'directions'):
        if f in body:
            data[f] = body[f].strip() if isinstance(body[f], str) else body[f]
    if 'archived' in body:
        data['archived'] = 1 if body['archived'] else 0

    RecipeModel.update_recipe(recipe_id, user_id, data)
    return _ok({'recipe_id': recipe_id, 'updated': True})


# ---------------------------------------------------------------------------
# Fitness (full export)
# ---------------------------------------------------------------------------

@api_bp.route('/<username>/fitness', methods=['GET'])
@api_key_required
def get_fitness(username):
    """Current state of all of a user's fitness data (soft-deleted rows excluded)."""
    if not (g.api_perm_read & PERM_FITNESS):
        return _err('Read permission denied', 403)
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    programs = db_manager.execute_query(
        '''SELECT f.* FROM fitness f
           WHERE f.userID = %s AND f.name IS NOT NULL
             AND f.id = (SELECT MAX(f2.id) FROM fitness f2 WHERE f2.fitnessID = f.fitnessID)
           ORDER BY f.created''',
        (user_id,),
    )
    schedule = db_manager.execute_query(
        '''SELECT fp.* FROM fitness_program fp
           WHERE fp.fitnessID IN (SELECT fitnessID FROM fitness WHERE userID = %s)
             AND fp.exerciseID IS NOT NULL
             AND fp.id = (SELECT MAX(fp2.id) FROM fitness_program fp2 WHERE fp2.programID = fp.programID)
           ORDER BY fp.day_of_week, fp.order_index''',
        (user_id,),
    )
    for p in programs:
        p['schedule'] = [e for e in schedule if e['fitnessID'] == p['fitnessID']]

    logs = db_manager.execute_query(
        '''SELECT fl.* FROM fitness_log fl
           WHERE fl.userID = %s AND fl.log_date IS NOT NULL
             AND fl.id = (SELECT MAX(fl2.id) FROM fitness_log fl2 WHERE fl2.logID = fl.logID)
           ORDER BY fl.log_date, fl.start_time''',
        (user_id,),
    )
    sets = db_manager.execute_query(
        '''SELECT ls.* FROM fitness_logSet ls
           WHERE ls.logID IN (SELECT logID FROM fitness_log WHERE userID = %s)
             AND ls.exerciseID IS NOT NULL
             AND ls.id = (SELECT MAX(ls2.id) FROM fitness_logSet ls2 WHERE ls2.logSetID = ls.logSetID)
           ORDER BY ls.set_number''',
        (user_id,),
    )
    for log in logs:
        log['sets'] = [s for s in sets if s['logID'] == log['logID']]

    body_weight = db_manager.execute_query(
        '''SELECT bw.* FROM fitness_bodyWeight bw
           WHERE bw.userID = %s
             AND bw.id = (SELECT MAX(bw2.id) FROM fitness_bodyWeight bw2
                          WHERE bw2.userID = bw.userID AND bw2.recorded = bw.recorded)
           ORDER BY bw.recorded''',
        (user_id,),
    )
    exercises = db_manager.execute_query(
        'SELECT * FROM fitness_exercise WHERE name IS NOT NULL ORDER BY name', ()
    )

    data = {'programs': programs, 'logs': logs, 'body_weight': body_weight, 'exercises': exercises}
    # ISO dates and plain numbers (jsonify would emit RFC-822 dates and Decimal strings)
    body = json.dumps({'data': data, 'error': None}, indent=2,
                      default=lambda v: v.isoformat() if hasattr(v, 'isoformat') else float(v))
    return Response(body, mimetype='application/json', headers={
        'Content-Disposition': f'inline; filename="{username}-fitness.json"',
    })


# ---------------------------------------------------------------------------
# Projects (agent collaboration surface)
# ---------------------------------------------------------------------------

@api_bp.route('/<username>/projects', methods=['GET'])
@api_key_required
def get_projects(username):
    err = _require_read(PERM_PROJECT)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)
    return _ok({'projects': ProjectModel.list_projects(user_id)})


@api_bp.route('/<username>/projects/<project_id>', methods=['GET'])
@api_key_required
def get_project(username, project_id):
    err = _require_read(PERM_PROJECT)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)
    detail = ProjectModel.get_detail(user_id, project_id)
    if detail is None:
        return _err('Project not found', 404)
    return _ok(detail)


@api_bp.route('/<username>/projects/<project_id>/status', methods=['POST'])
@api_key_required
def set_project_status(username, project_id):
    err = _require_write(PERM_PROJECT)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    body = request.get_json(silent=True) or {}
    status = body.get('status')
    next_step = body.get('next_step')
    if status is not None and status not in VALID_STATUS:
        return _err(f'status must be one of {", ".join(VALID_STATUS)}')
    if status is None and next_step is None:
        return _err('provide status and/or next_step')

    ok = ProjectModel.set_status(
        user_id, project_id, status=status, next_step=next_step, by=user_id,
    )
    if not ok:
        return _err('Project not found', 404)
    return _ok({'project_id': project_id})


@api_bp.route('/<username>/projects/<project_id>/messages', methods=['GET'])
@api_key_required
def get_project_messages(username, project_id):
    err = _require_read(PERM_PROJECT)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)
    if ProjectModel.get_project(user_id, project_id) is None:
        return _err('Project not found', 404)

    try:
        since = int(request.args.get('since', 0))
    except ValueError:
        return _err('since must be an integer')

    messages = ProjectModel.list_messages(project_id, since_id=since)
    cursor = messages[-1]['id'] if messages else since
    return _ok({'messages': messages, 'cursor': cursor})


@api_bp.route('/<username>/projects/<project_id>/messages', methods=['POST'])
@api_key_required
def create_project_message(username, project_id):
    err = _require_write(PERM_PROJECT)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)
    if ProjectModel.get_project(user_id, project_id) is None:
        return _err('Project not found', 404)

    body = request.get_json(silent=True) or {}
    kind = body.get('kind')
    text = (body.get('body') or '').strip()
    if kind not in AGENT_KINDS:
        return _err(f'kind must be one of {", ".join(AGENT_KINDS)}')

    meta = body.get('meta') if isinstance(body.get('meta'), dict) else None
    if kind == 'proposal':
        meta = meta or {}
        if not meta.get('title'):
            return _err('proposal requires meta.title')
    elif not text:
        return _err('body is required')

    message_id = ProjectModel.add_message(
        project_id, author='agent', kind=kind, body=text,
        meta=meta, by=user_id, user_id=user_id,
    )
    return _ok({'message_id': message_id}), 201


@api_bp.route('/<username>/projects/<project_id>/tasks', methods=['POST'])
@api_key_required
def create_project_task(username, project_id):
    err = _require_write(PERM_PROJECT)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)
    if ProjectModel.get_project(user_id, project_id) is None:
        return _err('Project not found', 404)

    body = request.get_json(silent=True) or {}
    title = (body.get('title') or '').strip()
    if not title:
        return _err('title is required')

    position = body.get('position')
    task_id = ProjectModel.add_task(
        project_id, title, note=(body.get('note') or None),
        position=position if isinstance(position, int) else None, by=user_id,
    )
    return _ok({'task_id': task_id}), 201


@api_bp.route('/<username>/projects/<project_id>/tasks/<task_id>', methods=['POST'])
@api_key_required
def update_project_task(username, project_id, task_id):
    err = _require_write(PERM_PROJECT)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)
    if ProjectModel.get_project(user_id, project_id) is None:
        return _err('Project not found', 404)

    body = request.get_json(silent=True) or {}
    fields = {k: body[k] for k in ('title', 'done', 'note', 'position') if k in body}
    if not fields:
        return _err('provide at least one of: title, done, note, position')

    ok = ProjectModel.update_task(project_id, task_id, by=user_id, **fields)
    if not ok:
        return _err('Task not found', 404)
    return _ok({'task_id': task_id})


@api_bp.route('/<username>/projects/<project_id>/tasks/<task_id>', methods=['DELETE'])
@api_key_required
def delete_project_task(username, project_id, task_id):
    err = _require_write(PERM_PROJECT)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)
    if ProjectModel.get_project(user_id, project_id) is None:
        return _err('Project not found', 404)

    if not ProjectModel.delete_task(project_id, task_id, by=user_id):
        return _err('Task not found', 404)
    return _ok({'task_id': task_id, 'deleted': True})


# ---------------------------------------------------------------------------
# Digest (written nightly by the local agent)
# ---------------------------------------------------------------------------

@api_bp.route('/<username>/digests', methods=['GET'])
@api_key_required
def get_digest(username):
    err = _require_read(PERM_DIGEST)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    date_str = request.args.get('date')
    if date_str:
        try:
            for_date = date.fromisoformat(date_str)
        except ValueError:
            return _err('Invalid date — use YYYY-MM-DD')
    else:
        for_date = DigestModel.latest_date(user_id)
        if not for_date:
            return _err('No digests yet', 404)

    d = DigestModel.get(user_id, for_date)
    if not d:
        return _err('No digest for that date', 404)
    return _ok({'date': for_date.isoformat(), 'title': d['title'], 'body': d['body']})


@api_bp.route('/<username>/digests', methods=['POST'])
@api_key_required
def create_digest(username):
    err = _require_write(PERM_DIGEST)
    if err:
        return err
    user_id = _get_user_id(username)
    if not user_id:
        return _err('User not found', 404)

    body = request.get_json(silent=True) or {}
    try:
        for_date = date.fromisoformat(body.get('date') or '')
    except ValueError:
        return _err('date is required — use YYYY-MM-DD')
    title = (body.get('title') or '').strip()
    text = (body.get('body') or '').strip()
    if not title or not text:
        return _err('title and body are required')

    DigestModel.save(user_id, for_date, title[:255], text, user_id)
    return _ok({'date': for_date.isoformat()}), 201


# ---------------------------------------------------------------------------
# Meals (iOS barcode scanner)
# ---------------------------------------------------------------------------

def _meal_owner(username: str, write: bool = False):
    """(user_id, None) if the key has meal access, else (None, error). Ownership is checked by api_key_required."""
    err = _require_read(PERM_MEAL) or (_require_write(PERM_MEAL) if write else None)
    if err:
        return None, err
    user_id = _get_user_id(username)
    if not user_id:
        return None, _err('User not found', 404)
    return user_id, None


def _meal_json(m: dict) -> dict:
    m = dict(m)
    m['eaten_at'] = m['eaten_at'].isoformat()
    for i in m.get('items', []):
        for k in ('quantity', 'kcal', 'protein', 'carbs', 'fat'):
            i[k] = float(i[k]) if i[k] is not None else None
    return m


@api_bp.route('/<username>/food/<code>', methods=['GET'])
@api_key_required
def get_food(username, code):
    _, err = _meal_owner(username)
    if err:
        return err
    try:
        food = FoodModel.lookup_code(code)
    except Exception as e:  # noqa: BLE001
        return _err(f'Open Food Facts lookup failed: {e}', 502)
    if not food:
        return _err('Food not found', 404)
    return _ok({k: (float(v) if isinstance(v, Decimal) else v) for k, v in food.items()})


@api_bp.route('/<username>/meals', methods=['GET'])
@api_key_required
def get_meals(username):
    user_id, err = _meal_owner(username)
    if err:
        return err
    try:
        day = date.fromisoformat(request.args.get('date') or date.today().isoformat())
    except ValueError:
        return _err('date must be YYYY-MM-DD')
    return _ok({'meals': [_meal_json(m) for m in MealModel.get_day(user_id, day)]})


@api_bp.route('/<username>/meals', methods=['POST'])
@api_key_required
def create_meal(username):
    user_id, err = _meal_owner(username, write=True)
    if err:
        return err
    body = request.get_json(silent=True) or {}
    name = (body.get('name') or '').strip()[:100]
    try:
        eaten_at = datetime.fromisoformat(body.get('eaten_at') or '')
    except ValueError:
        return _err('eaten_at must be ISO 8601 local time, e.g. 2026-10-01T18:30')
    if not name:
        return _err('name is required')
    return _ok({'meal_id': MealModel.save_meal(user_id, name, eaten_at.replace(tzinfo=None))}), 201


@api_bp.route('/<username>/meals/<meal_id>/items', methods=['POST'])
@api_key_required
def create_meal_item(username, meal_id):
    """Body: {"code": "...", "grams": 30} | {"foodID": "...", "grams": 30} | {"recipeID": "...", "servings": 1}"""
    user_id, err = _meal_owner(username, write=True)
    if err:
        return err
    if not MealModel.get_meal(meal_id, user_id):
        return _err('Meal not found', 404)
    body = request.get_json(silent=True) or {}
    try:
        if body.get('recipeID'):
            recipe = RecipeModel.get_recipe(body['recipeID'], user_id)
            if not recipe:
                return _err('Recipe not found', 404)
            item_id, unlinked = MealModel.add_recipe(user_id, meal_id, recipe, float(body.get('servings') or 1))
            return _ok({'item_id': item_id, 'unlinked': unlinked}), 201
        grams = float(body.get('grams') or 0)
        if grams <= 0:
            return _err('grams must be > 0')
        food = FoodModel.lookup_code(str(body['code'])) if body.get('code') else FoodModel.get(body.get('foodID') or '')
    except (TypeError, ValueError):
        return _err('grams/servings must be numbers')
    except Exception as e:  # noqa: BLE001
        return _err(f'Open Food Facts lookup failed: {e}', 502)
    if not food:
        return _err('Food not found', 404)
    return _ok({'item_id': MealModel.add_food(user_id, meal_id, food, grams)}), 201
