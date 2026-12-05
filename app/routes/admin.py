"""
JTTBH Admin Routes
====================
Routes for the administrator area.  Only users with PERM_ADMIN may access
any of these endpoints.

Routes
------
GET  /<username>/admin/users
    List all users grouped by approval status (pending first).

POST /<username>/admin/users/approve/post/<user_id>
    Approve a pending user: set approval_status='approved', active=1,
    insert default permissions (read=32766, write=32766), send approval email.

POST /<username>/admin/users/reject/post/<user_id>
    Reject a pending/approved user: set approval_status='rejected', active=0,
    send rejection email.

POST /<username>/admin/users/permissions/post/<user_id>
    Update perm_read and perm_write for an approved user by inserting a new
    ``user_permission`` row (append-only audit trail).

GET  /<username>/admin/log
    Show the 200 most recent rows from the ``log`` table.

GET  /<username>/admin/topics
    Manage the master topic list (shared tag vocabulary used by study and
    quote to prefill tagging).

GET  /<username>/admin/tracker
    Triage list of system errors, bug reports, and feature requests
    (``error_report`` table), filterable by type/status/priority.

GET  /<username>/admin/tracker/<report_id>
    Full detail of one report (stack trace, request context, reporter) with
    a status/priority/admin_notes update form.

POST /<username>/admin/tracker/update/post/<report_id>
    Update a report's status, priority, and/or admin notes.

Default permissions on approval
--------------------------------
read  = 32766  (2+4+8+16+32+64+128+256+512+1024+2048+4096+8192+16384 – everything except admin)
write = 32766
"""

import json
import re
import os
import platform
import subprocess
import uuid
from datetime import date, timedelta

from flask import (
    Blueprint,
    render_template,
    request,
    session,
    redirect,
    url_for,
    flash,
    abort,
)

from app.models.error_report_model import ErrorReportModel
from app.models.topic_model import TopicModel
from app.services.database import db_manager
from app.services.email_service import email_service
from app.services.decorators import (
    login_required,
    permission_required_read,
    permission_required_write,
    PERM_ADMIN,
    PERM_PODCAST,
    PERM_APPOINTMENT,
    PERM_DASHBOARD,
    PERM_TODO,
    PERM_HABIT,
    PERM_PROJECT,
    PERM_TRIAGE,
    PERM_BOOKMARK,
    PERM_FITNESS,
    PERM_CHORE,
    PERM_BOOK,
    PERM_JOURNAL,
    PERM_STUDY,
    PERM_QUOTE,
    PERM_RECIPE,
    PERM_SCRIPTURE,
    PERM_MEAL,
    PERM_RECOMMENDATION,
    PERM_TRIP,
    PERM_DIGEST,
)


# ---------------------------------------------------------------------------
# Blueprint
# ---------------------------------------------------------------------------

admin_bp = Blueprint('admin', __name__)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_PERM_READ  = 32766   # all non-admin feature bits (bits 1–14)
DEFAULT_PERM_WRITE = 32766

# Ordered list of (bit, label) for the permissions checkbox matrix
PERM_LABELS = [
    (PERM_ADMIN,       'Admin'),
    (PERM_APPOINTMENT, 'Appointment'),
    (PERM_DASHBOARD,   'Dashboard'),
    (PERM_TODO,        'Todo'),
    (PERM_HABIT,       'Habit'),
    (PERM_PROJECT,     'Project'),
    (PERM_BOOKMARK,    'Bookmark'),
    (PERM_FITNESS,     'Fitness'),
    (PERM_CHORE,       'Chore'),
    (PERM_BOOK,        'Book'),
    (PERM_JOURNAL,     'Journal'),
    (PERM_STUDY,       'Study'),
    (PERM_QUOTE,       'Quote'),
    (PERM_RECIPE,      'Recipe'),
    (PERM_SCRIPTURE,   'Scripture'),
    (PERM_MEAL,        'Meal'),
    (PERM_RECOMMENDATION, 'Recommendation'),
    (PERM_TRIP,        'Trip'),
    (PERM_DIGEST,      'Digest'),
]

# Bits the form shows. Saving replaces only these; any other bit a user holds
# (reserved Podcast/Triage bits, or a feature added later) is kept as it was.
_FORM_MASK = sum(bit for bit, _ in PERM_LABELS)


def merge_permission_bits(current: int, checked: list[int]) -> int:
    """Return *current* with the form-managed bits replaced by *checked*."""
    chosen = 0
    for bit in checked:
        chosen |= bit & _FORM_MASK
    return (int(current or 0) & ~_FORM_MASK) | chosen


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_all_users() -> list[dict]:
    """Return all user rows, pending ones first, then alphabetically."""
    return db_manager.execute_query(
        """
        SELECT
            u.userID,
            u.username,
            u.email,
            u.name,
            u.approval_status,
            u.active,
            u.admin,
            u.created,
            p.`read`  AS perm_read,
            p.`write` AS perm_write
        FROM `user` u
        LEFT JOIN user_permission p
            ON p.userID = u.userID
            AND p.id = (
                SELECT MAX(p2.id)
                FROM user_permission p2
                WHERE p2.userID = u.userID
            )
        ORDER BY
            FIELD(u.approval_status, 'pending', 'approved', 'rejected'),
            u.name
        """,
    )


def _get_user_by_id(user_id: str) -> dict | None:
    """Return a single user row by primary key."""
    return db_manager.execute_one(
        'SELECT * FROM `user` WHERE userID = %s',
        (user_id,),
    )


def _get_all_icons() -> list[dict]:
    return db_manager.execute_query(
        'SELECT imageID, name, description, svg FROM svg ORDER BY name'
    )


def _get_icon_by_id(image_id: str) -> dict | None:
    return db_manager.execute_one(
        'SELECT imageID, name, description, svg FROM svg WHERE imageID = %s',
        (image_id,),
    )


def _server_health() -> dict:
    """Return server metrics from /proc on Linux; empty dict with unavailable=True elsewhere."""
    info: dict = {}
    try:
        if platform.system() != 'Linux':
            info['unavailable'] = True
            return info

        with open('/proc/uptime') as f:
            secs = float(f.read().split()[0])
        days, rem = divmod(int(secs), 86400)
        hours, rem = divmod(rem, 3600)
        info['uptime'] = f"{days}d {hours}h {rem // 60}m"

        with open('/proc/loadavg') as f:
            parts = f.read().split()
        info['load'] = f"{parts[0]}, {parts[1]}, {parts[2]}"

        with open('/proc/meminfo') as f:
            mem: dict = {}
            for line in f:
                if ':' in line:
                    k, v = line.split(':', 1)
                    mem[k.strip()] = int(v.split()[0])
        total = mem.get('MemTotal', 1)
        avail = mem.get('MemAvailable', mem.get('MemFree', 0))
        info['mem_pct'] = round((total - avail) / total * 100, 1)

        st = os.statvfs('/')
        disk_total = st.f_blocks * st.f_frsize
        disk_free  = st.f_bfree  * st.f_frsize
        info['disk_pct'] = round((disk_total - disk_free) / disk_total * 100, 1)
    except Exception:
        info['unavailable'] = True
    return info


def _get_dashboard_stats() -> dict:
    """Aggregate stats for the admin dashboard."""
    user_row = db_manager.execute_one(
        "SELECT COUNT(*) as total, SUM(approval_status = 'pending') as pending FROM `user`"
    ) or {}

    req_today = (db_manager.execute_one(
        "SELECT COUNT(*) as n FROM log WHERE DATE(created) = CURDATE()"
    ) or {}).get('n', 0)
    req_week = (db_manager.execute_one(
        "SELECT COUNT(*) as n FROM log WHERE created >= DATE_SUB(NOW(), INTERVAL 7 DAY)"
    ) or {}).get('n', 0)
    req_total = (db_manager.execute_one(
        "SELECT COUNT(*) as n FROM log"
    ) or {}).get('n', 0)

    daily_rows = db_manager.execute_query(
        """
        SELECT DATE(created) as day, COUNT(*) as n
        FROM log
        WHERE created >= DATE_SUB(CURDATE(), INTERVAL 29 DAY)
        GROUP BY DATE(created)
        ORDER BY day
        """
    )
    day_map = {str(r['day']): r['n'] for r in daily_rows}
    today = date.today()
    chart_labels, chart_values = [], []
    for i in range(29, -1, -1):
        d = today - timedelta(days=i)
        chart_labels.append(d.strftime('%b %d'))
        chart_values.append(day_map.get(str(d), 0))

    top_pages = db_manager.execute_query(
        """
        SELECT resource, COUNT(*) as n
        FROM log
        WHERE created >= DATE_SUB(NOW(), INTERVAL 30 DAY)
          AND resource NOT LIKE '/static/%'
        GROUP BY resource
        ORDER BY n DESC
        LIMIT 15
        """
    )

    media_by_kind = db_manager.execute_query(
        """
        SELECT m.kind, COUNT(DISTINCT m.mediaID) as n
        FROM media m
        WHERE m.title IS NOT NULL
          AND m.id = (SELECT MAX(m2.id) FROM media m2 WHERE m2.mediaID = m.mediaID)
        GROUP BY m.kind
        ORDER BY m.kind
        """
    )

    todo_count = (db_manager.execute_one(
        """
        SELECT COUNT(DISTINCT t.todoID) as n
        FROM todo t
        WHERE t.title IS NOT NULL
          AND t.id = (SELECT MAX(t2.id) FROM todo t2 WHERE t2.todoID = t.todoID)
        """
    ) or {}).get('n', 0)

    habit_count = (db_manager.execute_one(
        """
        SELECT COUNT(DISTINCT h.habitID) as n
        FROM habit h
        WHERE h.name IS NOT NULL
          AND h.id = (SELECT MAX(h2.id) FROM habit h2 WHERE h2.habitID = h.habitID)
        """
    ) or {}).get('n', 0)

    return {
        'total_users':   user_row.get('total', 0),
        'pending_users': int(user_row.get('pending') or 0),
        'req_today':     req_today,
        'req_week':      req_week,
        'req_total':     req_total,
        'chart_labels':  json.dumps(chart_labels),
        'chart_values':  json.dumps(chart_values),
        'top_pages':     top_pages,
        'media_by_kind': media_by_kind,
        'todo_count':    todo_count,
        'habit_count':   habit_count,
    }


# ---------------------------------------------------------------------------
# Routes – GET
# ---------------------------------------------------------------------------

@admin_bp.route('/users')
@login_required
@permission_required_read(PERM_ADMIN)
def users(username: str):
    """Render the user management page."""
    all_users = _get_all_users()
    return render_template(
        'admin_users.html',
        username=username,
        area='admin',
        users=all_users,
        perm_labels=PERM_LABELS,
    )


@admin_bp.route('/errors')
@login_required
@permission_required_read(PERM_ADMIN)
def errors(username: str):
    """
    Render the error log page.

    Every 500 is written to ``error_report`` with its stack trace, so the
    recent ones are listed from there first: that works whatever user the
    app runs as. The service log follows. It is not filtered by priority:
    Python writes tracebacks to stderr, which journald files as info, so
    ``-p err`` hid all of them.
    """
    recent_errors = db_manager.execute_query(
        """
        SELECT reportID, title, url, username, created, status, stack_trace
        FROM error_report
        WHERE type = 'system_error'
        ORDER BY created DESC
        LIMIT 50
        """,
    )
    error_log  = None
    error_msg  = None

    if platform.system() != 'Linux':
        error_msg = 'Error logs are only available on the Linux production host (journalctl).'
    else:
        try:
            r = subprocess.run(
                ['journalctl', '-u', 'jttbh', '-n', '500', '--no-pager'],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode == 0:
                # journalctl prints "-- No entries --" with a warning on stderr
                # when the app's user may not read the journal.
                if r.stdout.strip() and r.stdout.strip() != '-- No entries --':
                    error_log = r.stdout
                else:
                    error_msg = r.stderr.strip() or 'The service log is empty.'
            else:
                error_msg = f'journalctl exited {r.returncode}: {r.stderr.strip()}'
        except FileNotFoundError:
            error_msg = 'journalctl not found on this host.'
        except Exception as exc:
            error_msg = f'Could not read error log: {exc}'

    return render_template(
        'admin_errors.html',
        username=username,
        area='admin',
        recent_errors=recent_errors,
        error_log=error_log,
        error_msg=error_msg,
    )


@admin_bp.route('/dashboard')
@login_required
@permission_required_read(PERM_ADMIN)
def dashboard(username: str):
    """Render the admin dashboard with site and server statistics."""
    return render_template(
        'admin_dashboard.html',
        username=username,
        area='admin',
        stats=_get_dashboard_stats(),
        health=_server_health(),
    )


@admin_bp.route('/log')
@login_required
@permission_required_read(PERM_ADMIN)
def log(username: str):
    """
    Render the access log: a summary of the period, then the requests.

    Asset and polling requests are hidden unless ``all=1``, because they are
    most of the table and say nothing about what people did. Pages of 100,
    newest first; ``before=<id>`` steps back.
    """
    q         = request.args.get('q',    '').strip()
    user_f    = request.args.get('user', '').strip()
    who       = request.args.get('who',  '').strip()      # '', 'users', 'anon'
    days      = request.args.get('days', '7').strip()
    show_all  = request.args.get('all') == '1'
    before    = request.args.get('before', type=int)
    try:
        days_n = max(1, min(int(days), 365))
    except ValueError:
        days_n = 7

    where, params = ['created >= NOW() - INTERVAL %s DAY'], [days_n]
    if not show_all:
        where.append(_LOG_NOISE_SQL)
    if q:
        where.append('resource LIKE %s')
        params.append(f'%{q}%')
    if user_f:
        where.append('username = %s')
        params.append(user_f)
    if who == 'users':
        where.append('username IS NOT NULL')
    elif who == 'anon':
        where.append('username IS NULL')
    where_sql = ' AND '.join(where)

    summary = db_manager.execute_one(
        f"""
        SELECT COUNT(*) AS requests,
               COUNT(DISTINCT username) AS users,
               SUM(username IS NULL) AS anonymous,
               COUNT(DISTINCT ip) AS ips
        FROM log WHERE {where_sql}
        """,
        tuple(params),
    )
    by_user = db_manager.execute_query(
        f"""
        SELECT COALESCE(username, '(signed out)') AS who, COUNT(*) AS n, MAX(created) AS last_seen
        FROM log WHERE {where_sql}
        GROUP BY username ORDER BY n DESC LIMIT 10
        """,
        tuple(params),
    )
    top_paths = db_manager.execute_query(
        f"""
        SELECT resource, COUNT(*) AS n
        FROM log WHERE {where_sql}
        GROUP BY resource ORDER BY n DESC LIMIT 10
        """,
        tuple(params),
    )

    page_where, page_params = where_sql, list(params)
    if before:
        page_where += ' AND id < %s'
        page_params.append(before)
    rows = db_manager.execute_query(
        f"""
        SELECT id, username, resource, `get`, `post`, ip, user_agent, created
        FROM log WHERE {page_where}
        ORDER BY id DESC
        LIMIT 100
        """,
        tuple(page_params),
    )
    for row in rows:
        row['agent'] = _short_agent(row.get('user_agent'))

    return render_template(
        'admin_log.html',
        username=username,
        area='admin',
        log_rows=rows,
        summary=summary or {},
        by_user=by_user,
        top_paths=top_paths,
        older_id=rows[-1]['id'] if len(rows) == 100 else None,
        filters={'q': q, 'user': user_f, 'who': who, 'days': days_n, 'all': show_all},
    )


# Requests that are not someone doing something: static files, icons and the
# JSON endpoints pages poll in the background.
_LOG_NOISE_SQL = (
    "resource NOT LIKE '/static/%%' AND resource NOT LIKE '/icon/%%' "
    "AND resource NOT LIKE '%%/json' AND resource NOT LIKE '%%/json/%%' "
    "AND resource <> '/favicon.ico'"
)


def _short_agent(ua: str | None) -> str:
    """'Safari on Mac', 'bot: Googlebot', … from a user-agent string."""
    if not ua:
        return ''
    low = ua.lower()
    match = re.search(r'[\w.-]*(?:bot|crawl|spider|scan)[\w.-]*|curl|wget|python-requests|go-http-client', low)
    if match:
        return 'bot: ' + match.group(0)[:40]
    browser = next((name for key, name in (
        ('edg/', 'Edge'), ('firefox/', 'Firefox'), ('chrome/', 'Chrome'), ('safari/', 'Safari'),
    ) if key in low), 'Other')
    system = next((name for key, name in (
        ('iphone', 'iPhone'), ('ipad', 'iPad'), ('android', 'Android'),
        ('mac os', 'Mac'), ('windows', 'Windows'), ('linux', 'Linux'),
    ) if key in low), '')
    return f'{browser} on {system}' if system else browser


# ---------------------------------------------------------------------------
# Routes – POST (PRG pattern)
# ---------------------------------------------------------------------------

@admin_bp.route('/users/approve/post/<user_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_ADMIN)
@permission_required_write(PERM_ADMIN)
def approve_user(username: str, user_id: str):
    """
    Approve a pending user.

    1. Set approval_status='approved', active=1.
    2. Insert a user_permission row with default read/write bits.
    3. Send approval notification email.
    4. PRG redirect to the users list.
    """
    target = _get_user_by_id(user_id)
    if target is None:
        abort(404)

    acting_user_id = session['user_id']

    db_manager.execute_update(
        """
        UPDATE `user`
        SET approval_status = 'approved',
            active = 1
        WHERE userID = %s
        """,
        (user_id,),
    )

    # Only insert permissions if none exist yet (avoid stacking)
    existing = db_manager.execute_one(
        'SELECT id FROM user_permission WHERE userID = %s ORDER BY id DESC LIMIT 1',
        (user_id,),
    )
    if existing is None:
        db_manager.execute_insert(
            """
            INSERT INTO user_permission (userID, `read`, `write`, created, created_by)
            VALUES (%s, %s, %s, NOW(), %s)
            """,
            (user_id, DEFAULT_PERM_READ, DEFAULT_PERM_WRITE, acting_user_id),
        )

    email_service.send_approval_notification(
        user_email=target['email'],
        username=target['username'],
        approved=True,
    )

    flash(f'User {target["username"]} has been approved.', 'success')
    return redirect(url_for('admin.users', username=username))


@admin_bp.route('/users/reject/post/<user_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_ADMIN)
@permission_required_write(PERM_ADMIN)
def reject_user(username: str, user_id: str):
    """
    Reject a user's registration.

    1. Set approval_status='rejected', active=0.
    2. Send rejection notification email.
    3. PRG redirect to the users list.
    """
    target = _get_user_by_id(user_id)
    if target is None:
        abort(404)

    db_manager.execute_update(
        """
        UPDATE `user`
        SET approval_status = 'rejected',
            active = 0
        WHERE userID = %s
        """,
        (user_id,),
    )

    email_service.send_approval_notification(
        user_email=target['email'],
        username=target['username'],
        approved=False,
    )

    flash(f'User {target["username"]} has been rejected.', 'message')
    return redirect(url_for('admin.users', username=username))


@admin_bp.route('/users/permissions/post/<user_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_ADMIN)
@permission_required_write(PERM_ADMIN)
def update_permissions(username: str, user_id: str):
    """
    Update permission bits for a user by inserting a new user_permission row.

    Form data
    ---------
    perm_read  – one value per checked read box (the bit)
    perm_write – one value per checked write box (the bit)

    Works without JavaScript: the browser sends each checked box and the
    server sums them, keeping any bit the form does not show.
    """
    target = _get_user_by_id(user_id)
    if target is None:
        abort(404)

    try:
        read_bits  = [int(v) for v in request.form.getlist('perm_read')]
        write_bits = [int(v) for v in request.form.getlist('perm_write')]
    except (ValueError, TypeError):
        flash('Invalid permission values.', 'error')
        return redirect(url_for('admin.users', username=username))

    current = db_manager.execute_one(
        'SELECT `read`, `write` FROM user_permission WHERE userID = %s ORDER BY id DESC LIMIT 1',
        (user_id,),
    ) or {}
    perm_read  = merge_permission_bits(current.get('read'),  read_bits)
    perm_write = merge_permission_bits(current.get('write'), write_bits)

    acting_user_id = session['user_id']

    db_manager.execute_insert(
        """
        INSERT INTO user_permission (userID, `read`, `write`, created, created_by)
        VALUES (%s, %s, %s, NOW(), %s)
        """,
        (user_id, perm_read, perm_write, acting_user_id),
    )

    flash(f'Permissions updated for {target["username"]}.', 'success')
    return redirect(url_for('admin.users', username=username))


# ---------------------------------------------------------------------------
# Routes – Icons
# ---------------------------------------------------------------------------

@admin_bp.route('/icons')
@login_required
@permission_required_read(PERM_ADMIN)
def icons(username: str):
    """Render the icon management page."""
    return render_template(
        'admin_icons.html',
        username=username,
        area='admin',
        icons=_get_all_icons(),
    )


@admin_bp.route('/icon/create/post', methods=['POST'])
@login_required
@permission_required_read(PERM_ADMIN)
@permission_required_write(PERM_ADMIN)
def icon_create(username: str):
    """Insert a new SVG icon."""
    name = request.form.get('name', '').strip()
    svg  = request.form.get('svg',  '').strip()
    if not name or not svg:
        flash('Name and SVG code are required.', 'error')
        return redirect(url_for('admin.icons', username=username))
    description = request.form.get('description', '').strip() or None
    db_manager.execute_insert(
        'INSERT INTO svg (imageID, name, description, svg, created_by) VALUES (%s, %s, %s, %s, %s)',
        (str(uuid.uuid4()), name, description, svg, session['user_id']),
    )
    flash(f'Icon "{name}" added.', 'success')
    return redirect(url_for('admin.icons', username=username))


@admin_bp.route('/icon/update/post/<image_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_ADMIN)
@permission_required_write(PERM_ADMIN)
def icon_update(username: str, image_id: str):
    """Update an existing SVG icon."""
    if _get_icon_by_id(image_id) is None:
        abort(404)
    name = request.form.get('name', '').strip()
    svg  = request.form.get('svg',  '').strip()
    if not name or not svg:
        flash('Name and SVG code are required.', 'error')
        return redirect(url_for('admin.icons', username=username))
    description = request.form.get('description', '').strip() or None
    db_manager.execute_update(
        'UPDATE svg SET name=%s, description=%s, svg=%s WHERE imageID=%s',
        (name, description, svg, image_id),
    )
    flash(f'Icon "{name}" updated.', 'success')
    return redirect(url_for('admin.icons', username=username))


@admin_bp.route('/icon/delete/post/<image_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_ADMIN)
@permission_required_write(PERM_ADMIN)
def icon_delete(username: str, image_id: str):
    """Hard-delete an SVG icon."""
    icon = _get_icon_by_id(image_id)
    if icon is None:
        abort(404)
    db_manager.execute_update('DELETE FROM svg WHERE imageID=%s', (image_id,))
    flash(f'Icon "{icon["name"]}" deleted.', 'success')
    return redirect(url_for('admin.icons', username=username))


# ---------------------------------------------------------------------------
# Routes – Topics (master tag list, shared across features)
# ---------------------------------------------------------------------------

@admin_bp.route('/topics')
@login_required
@permission_required_read(PERM_ADMIN)
def topics(username: str):
    """Render the topic management page."""
    return render_template(
        'admin_topics.html',
        username=username,
        area='admin',
        topics=TopicModel.get_all(),
    )


@admin_bp.route('/topic/create/post', methods=['POST'])
@login_required
@permission_required_read(PERM_ADMIN)
@permission_required_write(PERM_ADMIN)
def topic_create(username: str):
    """Add a new topic."""
    name = request.form.get('name', '').strip()
    if not name:
        flash('Topic name is required.', 'error')
        return redirect(url_for('admin.topics', username=username))
    if TopicModel.create(name, session['user_id']) is None:
        flash(f'Topic "{name}" already exists.', 'warning')
    else:
        flash(f'Topic "{name}" added.', 'success')
    return redirect(url_for('admin.topics', username=username))


@admin_bp.route('/topic/delete/post/<int:topic_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_ADMIN)
@permission_required_write(PERM_ADMIN)
def topic_delete(username: str, topic_id: int):
    """Delete a topic."""
    TopicModel.delete(topic_id)
    flash('Topic deleted.', 'success')
    return redirect(url_for('admin.topics', username=username))


# ---------------------------------------------------------------------------
# Routes – Tracker (system errors, bug reports, feature requests)
# ---------------------------------------------------------------------------

@admin_bp.route('/tracker')
@login_required
@permission_required_read(PERM_ADMIN)
def tracker(username: str):
    """Render the triage list, filterable by type/status/priority."""
    type_f     = request.args.get('type',     '').strip()
    status_f   = request.args.get('status',   '').strip()
    priority_f = request.args.get('priority', '').strip()

    reports = ErrorReportModel.get_all(
        type=type_f or None,
        status=status_f or None,
        priority=priority_f or None,
    )

    return render_template(
        'admin_tracker.html',
        username=username,
        area='admin',
        reports=reports,
        counts=ErrorReportModel.counts(),
        filters={'type': type_f, 'status': status_f, 'priority': priority_f},
    )


@admin_bp.route('/tracker/<report_id>')
@login_required
@permission_required_read(PERM_ADMIN)
def tracker_detail(username: str, report_id: str):
    """Render the full detail of one report, with a status/priority/notes update form."""
    report = ErrorReportModel.get_by_id(report_id)
    if report is None:
        abort(404)
    return render_template(
        'admin_tracker_detail.html',
        username=username,
        area='admin',
        report=report,
    )


@admin_bp.route('/tracker/update/post/<report_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_ADMIN)
@permission_required_write(PERM_ADMIN)
def tracker_update(username: str, report_id: str):
    """Update a report's status, priority, and/or admin notes."""
    if ErrorReportModel.get_by_id(report_id) is None:
        abort(404)
    ErrorReportModel.update(
        report_id,
        status=request.form.get('status') or None,
        priority=request.form.get('priority') or None,
        admin_notes=request.form.get('admin_notes', '').strip() or None,
    )
    flash('Report updated.', 'success')
    return redirect(url_for('admin.tracker_detail', username=username, report_id=report_id))
