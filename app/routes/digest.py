"""
JTTBH Digest Routes
===================
Read-only page for the daily digest the local agent posts through
``POST /api/v1/<username>/digests``.

GET /<username>/digest/                    latest digest (or an empty page)
GET /<username>/digest/view/<YYYY-MM-DD>   that day's digest, with previous/next links
"""

from datetime import date

from flask import Blueprint, abort, redirect, render_template, url_for

from app.models.digest_model import DigestModel, render_safe
from app.services.database import db_manager
from app.services.decorators import (
    PERM_DIGEST,
    login_required,
    permission_required_read,
)

digest_bp = Blueprint('digest', __name__)


def _user_id(username: str) -> str:
    row = db_manager.execute_one('SELECT userID FROM `user` WHERE username = %s', (username,))
    if not row:
        abort(404)
    return row['userID']


@digest_bp.route('/')
@login_required
@permission_required_read(PERM_DIGEST)
def index(username: str):
    latest = DigestModel.latest_date(_user_id(username))
    if latest:
        return redirect(url_for('digest.view', username=username, day=latest.isoformat()))
    return render_template('digest_view.html', username=username, digest=None,
                           html=None, day=None, prev_day=None, next_day=None)


@digest_bp.route('/view/<day>')
@login_required
@permission_required_read(PERM_DIGEST)
def view(username: str, day: str):
    try:
        for_date = date.fromisoformat(day)
    except ValueError:
        abort(404)
    user_id = _user_id(username)
    digest = DigestModel.get(user_id, for_date)
    prev_day, next_day = DigestModel.neighbours(user_id, for_date)
    return render_template(
        'digest_view.html', username=username, digest=digest,
        html=render_safe(digest['body']) if digest else None,
        day=for_date, prev_day=prev_day, next_day=next_day,
    )
