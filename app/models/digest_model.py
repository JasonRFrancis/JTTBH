"""
Digest Model
============
One markdown document per user per day, written by the local agent through
the API and read on ``/<username>/digest/``.

Insert-only: the current digest for a day is the latest row for
(userID, digest_date).  A row with ``title`` NULL soft-deletes that day.

Dashboard summary: the agent puts a short ``## Summary`` section in the body;
``summary_of`` cuts it out (up to the next ``#``/``##`` heading) for the
dashboard. No summary section means no dashboard widget.

Rendering: the body is a summary of email, calendar and saved links, so it can
carry text an outside sender wrote.  Unlike the site-wide ``markdown`` filter
(which trusts its authors), ``render_safe`` escapes raw HTML and drops links
whose scheme is not http, https or mailto.

Public API
----------
    DigestModel.get(user_id, for_date)       -> dict | None
    DigestModel.latest_date(user_id)         -> date | None
    DigestModel.neighbours(user_id, for_date) -> (date | None, date | None)
    DigestModel.save(user_id, for_date, title, body, created_by) -> int
    summary_of(body)                         -> str | None
    render_safe(body)                        -> Markup
"""

import re
from datetime import date
from xml.etree.ElementTree import Element

import markdown as md_module
from markdown.treeprocessors import Treeprocessor
from markupsafe import Markup

from app.services.database import db_manager

SAFE_SCHEMES = ('http://', 'https://', 'mailto:')

# Latest row per day, excluding soft-deleted days.
_CURRENT = """
    FROM digest d
    WHERE d.userID = %s
      AND d.id = (SELECT MAX(d2.id) FROM digest d2
                  WHERE d2.userID = d.userID AND d2.digest_date = d.digest_date)
      AND d.title IS NOT NULL
"""


class _DropUnsafeLinks(Treeprocessor):
    def run(self, root: Element):
        for el in root.iter():
            for attr in ('href', 'src'):
                val = el.get(attr)
                if val is not None and not val.strip().lower().startswith(SAFE_SCHEMES):
                    del el.attrib[attr]


_SUMMARY_HEADING = re.compile(r'^##[ \t]+summary[ \t]*#*[ \t]*$', re.IGNORECASE | re.MULTILINE)
_NEXT_HEADING = re.compile(r'^#{1,2}[ \t]', re.MULTILINE)
SUMMARY_MAX = 2000  # keep a runaway summary from flooding the dashboard


def summary_of(body: str) -> str | None:
    """The text of the body's ``## Summary`` section, or None if it has none."""
    match = _SUMMARY_HEADING.search(body or '')
    if not match:
        return None
    rest = body[match.end():]
    end = _NEXT_HEADING.search(rest)
    text = (rest[:end.start()] if end else rest).strip()
    return text[:SUMMARY_MAX] or None


def render_safe(body: str) -> Markup:
    if not body:
        return Markup('')
    md = md_module.Markdown(extensions=['nl2br'], output_format='html')
    md.preprocessors.deregister('html_block')
    md.inlinePatterns.deregister('html')
    md.treeprocessors.register(_DropUnsafeLinks(md), 'drop_unsafe_links', 0)
    return Markup(md.convert(body))


class DigestModel:

    @staticmethod
    def get(user_id: str, for_date: date) -> dict | None:
        return db_manager.execute_one(
            'SELECT d.digest_date, d.title, d.body, d.created' + _CURRENT +
            ' AND d.digest_date = %s', (user_id, for_date))

    @staticmethod
    def latest_date(user_id: str) -> date | None:
        row = db_manager.execute_one(
            'SELECT MAX(d.digest_date) AS digest_date' + _CURRENT, (user_id,))
        return row['digest_date'] if row else None

    @staticmethod
    def neighbours(user_id: str, for_date: date) -> tuple[date | None, date | None]:
        prev = db_manager.execute_one(
            'SELECT MAX(d.digest_date) AS digest_date' + _CURRENT +
            ' AND d.digest_date < %s', (user_id, for_date))
        nxt = db_manager.execute_one(
            'SELECT MIN(d.digest_date) AS digest_date' + _CURRENT +
            ' AND d.digest_date > %s', (user_id, for_date))
        return (prev['digest_date'] if prev else None,
                nxt['digest_date'] if nxt else None)

    @staticmethod
    def save(user_id: str, for_date: date, title: str, body: str, created_by: str) -> int:
        return db_manager.execute_insert(
            'INSERT INTO digest (userID, digest_date, title, body, created, created_by) '
            'VALUES (%s, %s, %s, %s, NOW(), %s)',
            (user_id, for_date, title, body, created_by))
