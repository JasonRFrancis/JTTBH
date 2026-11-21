"""
JTTBH Recommendation Routes
===========================
One markdown document per user, edited in a textarea and shown read-only to
anyone.  Every heading has a stable public link.

Public (no login):
GET  /<username>/recommendation/                       whole document
GET  /<username>/recommendation/section/<slug>          one heading + everything under it

Owner:
GET  /<username>/recommendation/edit                   textarea
POST /<username>/recommendation/update/post            save (or stage a draft if headings were renamed)
GET  /<username>/recommendation/confirm/<draft_id>     keep-or-new link per renamed heading
POST /<username>/recommendation/confirm/post/<draft_id>

Storage: ``recommendation`` is insert-only.  The latest row with ``draft = 0``
is current.  ``anchors`` is a JSON list of slugs, one per heading, in document
order.  A draft row holds a body waiting on the confirm step (anchors NULL).

Heading matching: old and new heading texts are diffed with
``difflib.SequenceMatcher``.  Unchanged headings keep their slug silently,
inserted headings get a new slug, and headings in a "replace" block are
treated as renames — the user decides whether each keeps its old link.
"""

import json
import re
from datetime import datetime
from difflib import SequenceMatcher

import markdown as md_module
from flask import (
    Blueprint,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from markupsafe import Markup

from app.services.database import db_manager
from app.services.decorators import (
    PERM_RECOMMENDATION,
    login_required,
    permission_required_read,
    permission_required_write,
)

recommendation_bp = Blueprint('recommendation', __name__)

# ATX headings only.  Closing hashes need a preceding space (so "C#" survives).
# ponytail: setext (underlined) headings are not linkable; add if anyone uses them.
HEADING_RE = re.compile(r'^(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$')
FENCE_RE = re.compile(r'^\s*(```|~~~)')


# ---------------------------------------------------------------------------
# Pure helpers (tested in test/test_recommendation.py)
# ---------------------------------------------------------------------------

def parse_headings(body: str) -> list[dict]:
    """Return [{'line', 'level', 'text'}] for each ATX heading outside code fences."""
    headings, in_fence = [], False
    for i, line in enumerate(body.split('\n')):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        m = None if in_fence else HEADING_RE.match(line)
        if m:
            headings.append({'line': i, 'level': len(m.group(1)), 'text': m.group(2)})
    return headings


def slugify(text: str) -> str:
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-') or 'section'


def match_headings(old_texts: list[str], old_anchors: list[str],
                   new_texts: list[str]) -> tuple[dict, list[dict]]:
    """
    Diff old vs new heading texts.

    Returns (kept, changes):
      kept    {new_index: slug} for headings whose text is unchanged
      changes [{'index', 'old', 'new', 'anchor'}] for renamed headings
    Inserted headings appear in neither and get a fresh slug later.
    """
    kept, changes = {}, []
    sm = SequenceMatcher(None, old_texts, new_texts, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == 'equal':
            for k in range(i2 - i1):
                kept[j1 + k] = old_anchors[i1 + k]
        elif op == 'replace':
            for i, j in zip(range(i1, i2), range(j1, j2)):
                changes.append({'index': j, 'old': old_texts[i],
                                'new': new_texts[j], 'anchor': old_anchors[i]})
    return kept, changes


def assign_anchors(new_texts: list[str], kept: dict) -> list[str]:
    """Kept slugs stay; every other heading gets a unique slug from its text."""
    used = set(kept.values())
    anchors = []
    for j, text in enumerate(new_texts):
        if j in kept:
            anchors.append(kept[j])
            continue
        base = slug = slugify(text)
        n = 2
        while slug in used:
            slug = f'{base}-{n}'
            n += 1
        used.add(slug)
        anchors.append(slug)
    return anchors


def section_range(headings: list[dict], idx: int, line_count: int) -> tuple[int, int]:
    """Line range [start, end) of heading idx and its subsections."""
    level = headings[idx]['level']
    for h in headings[idx + 1:]:
        if h['level'] <= level:
            return headings[idx]['line'], h['line']
    return headings[idx]['line'], line_count


def render_doc(lines: list[str], headings: list[dict], anchors: list[str],
               link_for, offset: int = 0) -> Markup:
    """Render markdown with each heading given its slug as id plus a share link."""
    lines = list(lines)
    for h, slug in zip(headings, anchors):
        i = h['line'] - offset
        if 0 <= i < len(lines):
            lines[i] = (f'{"#" * h["level"]} {h["text"]} '
                        f'[#]({link_for(slug)}){{: .share-link title="Link to this section" }} '
                        f'{{: #{slug} }}')
    # Same rendering as the site-wide `markdown` filter, plus attr_list for ids.
    return Markup(md_module.markdown('\n'.join(lines),
                                     extensions=['nl2br', 'attr_list'],
                                     output_format='html'))


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def _current(user_id: str) -> dict:
    row = db_manager.execute_one(
        'SELECT body, anchors FROM recommendation WHERE userID = %s AND draft = 0 '
        'ORDER BY id DESC LIMIT 1', (user_id,))
    if not row:
        return {'body': '', 'anchors': []}
    return {'body': row['body'], 'anchors': json.loads(row['anchors'] or '[]')}


def _save(user_id: str, body: str, anchors: list[str] | None, draft: int = 0) -> int:
    return db_manager.execute_insert(
        'INSERT INTO recommendation (userID, body, anchors, draft, created, created_by) '
        'VALUES (%s, %s, %s, %s, %s, %s)',
        (user_id, body, None if anchors is None else json.dumps(anchors),
         draft, datetime.now(), session['user_id']))


def _user_id_for(username: str) -> str:
    row = db_manager.execute_one('SELECT userID FROM `user` WHERE username = %s', (username,))
    if not row:
        abort(404)
    return row['userID']


def _draft(user_id: str, draft_id: int) -> dict:
    row = db_manager.execute_one(
        'SELECT body FROM recommendation WHERE id = %s AND userID = %s AND draft = 1',
        (draft_id, user_id))
    if not row:
        abort(404)
    return row


def _diff(user_id: str, body: str):
    cur = _current(user_id)
    old_texts = [h['text'] for h in parse_headings(cur['body'])]
    new_texts = [h['text'] for h in parse_headings(body)]
    # Defensive: a hand-edited row with mismatched anchors falls back to fresh slugs.
    if len(old_texts) != len(cur['anchors']):
        old_texts, cur['anchors'] = [], []
    kept, changes = match_headings(old_texts, cur['anchors'], new_texts)
    return new_texts, kept, changes


# ---------------------------------------------------------------------------
# Public views
# ---------------------------------------------------------------------------

def _public(username: str, slug: str | None):
    doc = _current(_user_id_for(username))
    lines = doc['body'].split('\n')
    headings = parse_headings(doc['body'])
    anchors = doc['anchors']
    link_for = lambda s: url_for('recommendation.section', username=username, slug=s)  # noqa: E731

    if slug is None:
        html, title = render_doc(lines, headings, anchors, link_for), None
    else:
        if slug not in anchors:
            abort(404)
        idx = anchors.index(slug)
        start, end = section_range(headings, idx, len(lines))
        inner = [(h, a) for h, a in zip(headings, anchors) if start <= h['line'] < end]
        html = render_doc(lines[start:end], [h for h, _ in inner], [a for _, a in inner],
                          link_for, offset=start)
        title = headings[idx]['text']

    return render_template(
        'recommendation_index.html',
        username=username, html=html, section_title=title,
        is_owner=session.get('username') == username,
    )


@recommendation_bp.route('/')
def index(username: str):
    return _public(username, None)


@recommendation_bp.route('/section/<slug>')
def section(username: str, slug: str):
    return _public(username, slug)


# ---------------------------------------------------------------------------
# Owner views
# ---------------------------------------------------------------------------

@recommendation_bp.route('/edit')
@login_required
@permission_required_read(PERM_RECOMMENDATION)
def edit(username: str):
    return render_template('recommendation_edit.html', username=username,
                           body=_current(_user_id_for(username))['body'])


@recommendation_bp.route('/update/post', methods=['POST'])
@login_required
@permission_required_read(PERM_RECOMMENDATION)
@permission_required_write(PERM_RECOMMENDATION)
def update(username: str):
    user_id = _user_id_for(username)
    body = request.form.get('body', '').replace('\r\n', '\n').strip()
    new_texts, kept, changes = _diff(user_id, body)
    if changes:
        draft_id = _save(user_id, body, None, draft=1)
        return redirect(url_for('recommendation.confirm', username=username, draft_id=draft_id))
    _save(user_id, body, assign_anchors(new_texts, kept))
    flash('Recommendations saved.', 'success')
    return redirect(url_for('recommendation.edit', username=username))


@recommendation_bp.route('/confirm/<int:draft_id>')
@login_required
@permission_required_read(PERM_RECOMMENDATION)
def confirm(username: str, draft_id: int):
    user_id = _user_id_for(username)
    _, _, changes = _diff(user_id, _draft(user_id, draft_id)['body'])
    for c in changes:
        c['new_anchor'] = slugify(c['new'])  # preview only; may get a -2 suffix on save
    return render_template('recommendation_confirm.html', username=username,
                           draft_id=draft_id, changes=changes)


@recommendation_bp.route('/confirm/post/<int:draft_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_RECOMMENDATION)
@permission_required_write(PERM_RECOMMENDATION)
def confirm_post(username: str, draft_id: int):
    user_id = _user_id_for(username)
    body = _draft(user_id, draft_id)['body']
    new_texts, kept, changes = _diff(user_id, body)
    for c in changes:
        if request.form.get(f'keep_{c["index"]}', '1') == '1':
            kept[c['index']] = c['anchor']
    _save(user_id, body, assign_anchors(new_texts, kept))
    flash('Recommendations saved.', 'success')
    return redirect(url_for('recommendation.edit', username=username))
