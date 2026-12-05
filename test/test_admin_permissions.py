"""
Admin permission form
=====================
Why this matters: the Users page once listed only bits up to Quote, so saving it
silently stripped Recipe, Meal, Recommendation, Trip and Digest from the user.
Saving must change only the boxes the admin saw, and keep every other bit.

Run: pytest test/test_admin_permissions.py -v
"""
from app.routes.admin import PERM_LABELS, merge_permission_bits
from app.services.decorators import (
    PERM_DIGEST, PERM_MEAL, PERM_PODCAST, PERM_RECIPE, PERM_TODO, PERM_TRIAGE, PERM_TRIP,
)


def test_every_live_feature_has_a_checkbox():
    shown = {bit for bit, _ in PERM_LABELS}
    for bit in (PERM_RECIPE, PERM_MEAL, PERM_TRIP, PERM_DIGEST):
        assert bit in shown


def test_saving_keeps_bits_the_form_does_not_show():
    # Reserved bits have no checkbox; an admin save must not wipe them.
    current = PERM_PODCAST | PERM_TRIAGE | PERM_TODO
    assert merge_permission_bits(current, [PERM_TODO]) == current


def test_unchecking_a_box_removes_only_that_bit():
    current = PERM_TODO | PERM_DIGEST
    assert merge_permission_bits(current, [PERM_DIGEST]) == PERM_DIGEST


def test_newer_feature_bits_survive_a_save():
    current = PERM_TODO | PERM_RECIPE | PERM_MEAL | PERM_TRIP | PERM_DIGEST
    checked = [PERM_TODO, PERM_RECIPE, PERM_MEAL, PERM_TRIP, PERM_DIGEST]
    assert merge_permission_bits(current, checked) == current


def test_forged_values_cannot_set_bits_outside_the_form():
    # A hand-crafted POST of a huge number must not grant hidden bits.
    assert merge_permission_bits(0, [2**40 - 1]) & PERM_TRIAGE == 0
