"""
Unit tests: recommendation heading links
========================================
Why this matters:

* Section links get shared publicly. Editing body text, or adding and removing
  other headings, must never change an existing heading's link without asking.
* A renamed heading has to show up as a "change" so the user can choose
  keep-or-new. If it slipped through silently, links would break or point at the wrong content.
* A section link has to include its subsections and stop at the next
  heading at the same or a higher level.

Pure functions only; no database.

Run: pytest test/test_recommendation.py -v
"""

from app.routes.recommendation import (
    assign_anchors,
    match_headings,
    parse_headings,
    section_range,
)

DOC = """# Books
Good ones.
## Fiction
```
# not a heading
```
## C#
# Music
"""


def test_parse_skips_code_fences_and_keeps_trailing_hash():
    texts = [h['text'] for h in parse_headings(DOC)]
    assert texts == ['Books', 'Fiction', 'C#', 'Music']


def test_unchanged_headings_keep_links_when_others_inserted_or_removed():
    old, anchors = ['Books', 'Fiction', 'Music'], ['books', 'fic', 'music']
    kept, changes = match_headings(old, anchors, ['Intro', 'Books', 'Music'])
    assert changes == []          # Fiction deleted, Intro inserted: nothing to ask
    assert assign_anchors(['Intro', 'Books', 'Music'], kept) == ['intro', 'books', 'music']


def test_rename_is_reported_not_silently_relinked():
    kept, changes = match_headings(['Books', 'Music'], ['books', 'music'],
                                   ['Favorite Books', 'Music'])
    assert [(c['index'], c['anchor']) for c in changes] == [(0, 'books')]
    assert 0 not in kept


def test_new_link_never_collides_with_a_kept_link():
    # The user keeps /books on a renamed heading, and a new heading is also called "Books".
    anchors = assign_anchors(['Favorite Books', 'Books'], {0: 'books'})
    assert anchors == ['books', 'books-2']


def test_section_includes_subsections_and_stops_at_same_level():
    hs = parse_headings(DOC)
    lines = DOC.split('\n')
    start, end = section_range(hs, 0, len(lines))            # Books
    assert lines[start:end][-1] == '## C#'
    assert lines[end] == '# Music'
    assert section_range(hs, 1, len(lines))[1] == hs[2]['line']  # Fiction stops at C#
