"""
Unit Tests: recipe cleanup (measurements, link extraction, category merge)
==========================================================================
Why these matter:

* Ingredients must be stored as decimal amount + standard unit + item so
  scaling, nutrition linking and display all work. Imported recipes arrive as
  free text ('1 ½ cups milk', '2 to 3 Tbsp. oil'), so the parser has to split
  those reliably, keeping the cook's units (no metric conversion).
* The link-extraction command fills recipes that were saved as just a URL. It
  must never overwrite what Jason already typed, and must not import a site's
  own category, which is how the category list grew past 12.
* The category merge rewrites every affected recipe; a mapping typo must not
  silently leave more than 12 categories or touch recipes that don't change.

Run: pytest test/test_recipe_cleanup.py -v
"""

import importlib.util
import os

import pytest

from app.routes.recipe import _parse_jsonld
from app.services.recipe_utils import parse_ingredient_text

_CLAUDE = os.path.join(os.path.dirname(__file__), '..', 'claude')


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_CLAUDE, f'{name}.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestIngredientParsing:
    @pytest.mark.parametrize('text, expected', [
        ('1 ½ cups milk', {'amount': '1.5', 'unit': 'cup', 'item': 'milk', 'note': ''}),
        ('1½ cups flour, sifted', {'amount': '1.5', 'unit': 'cup', 'item': 'flour', 'note': 'sifted'}),
        ('2 to 3 Tbsp. olive oil', {'amount': '2-3', 'unit': 'tbsp', 'item': 'olive oil', 'note': ''}),
        ('1-2 cloves garlic, minced', {'amount': '1-2', 'unit': 'clove', 'item': 'garlic', 'note': 'minced'}),
        ('3 fl oz cream', {'amount': '3', 'unit': 'fl oz', 'item': 'cream', 'note': ''}),
        ('1 1/2 lbs flank steak', {'amount': '1.5', 'unit': 'lb', 'item': 'flank steak', 'note': ''}),
        ('2 TB honey', {'amount': '2', 'unit': 'tbsp', 'item': 'honey', 'note': ''}),
    ])
    def test_free_text_becomes_amount_unit_item(self, text, expected):
        assert parse_ingredient_text(text) == expected

    def test_package_size_goes_to_note_not_item(self):
        # Otherwise the item reads '(15 oz) can black beans' and the can is lost as a unit
        assert parse_ingredient_text('1 (15 oz) can black beans, drained') == {
            'amount': '1', 'unit': 'can', 'item': 'black beans', 'note': '15 oz, drained'}

    def test_units_are_not_converted(self):
        # Jason chose to keep units as written, only in a consistent form
        assert parse_ingredient_text('2 cups sugar')['unit'] == 'cup'
        assert parse_ingredient_text('2 cups sugar')['amount'] == '2'

    def test_no_amount_left_whole(self):
        assert parse_ingredient_text('salt to taste') == {
            'amount': '', 'unit': '', 'item': 'salt to taste', 'note': ''}


class TestJsonLd:
    def test_howto_sections_keep_their_steps(self):
        # Many sites group steps in HowToSection; those used to come back empty
        data = {'name': 'Pie', 'recipeInstructions': [
            {'@type': 'HowToSection', 'name': 'Crust', 'itemListElement': [
                {'@type': 'HowToStep', 'text': 'Mix.'}, {'@type': 'HowToStep', 'text': 'Chill.'}]},
            {'@type': 'HowToStep', 'text': 'Bake.'},
        ]}
        assert _parse_jsonld(data)['directions'] == ['Mix.', 'Chill.', 'Bake.']


class TestFillMissing:
    fill_missing = staticmethod(_load('extract_link_recipes').fill_missing)

    def test_fills_only_empty_fields(self):
        recipe = {'ingredients_list': [], 'directions_list': ['My own step'], 'servings': '4',
                  'prep_time': None, 'cook_time': None}
        extracted = {'ingredients': [{'item': 'x'}], 'directions': ['Site step'], 'servings': '6',
                     'prep_time': '10m', 'type': 'Main Course'}
        assert self.fill_missing(recipe, extracted) == {
            'ingredients': [{'item': 'x'}], 'prep_time': '10m'}

    def test_never_imports_site_category(self):
        recipe = {'ingredients_list': [], 'directions_list': []}
        assert 'type' not in self.fill_missing(recipe, {'type': 'Weeknight Dinner', 'directions': ['a']})


class TestPlanMerge:
    plan_merge = staticmethod(_load('merge_recipe_categories').plan_merge)

    def test_maps_case_insensitively_and_skips_unchanged(self):
        recipes = [
            {'recipeID': '1', 'type': 'chicken '},
            {'recipeID': '2', 'type': 'Mains'},
            {'recipeID': '3', 'type': 'Cookies'},
            {'recipeID': '4', 'type': None},
        ]
        changes, after = self.plan_merge(recipes, {'Chicken': 'Mains', 'cookies': 'Desserts'})
        assert changes == [('1', 'chicken', 'Mains'), ('3', 'Cookies', 'Desserts')]
        assert after == {'Mains': 2, 'Desserts': 1, 'Uncategorized': 1}

    def test_accented_spellings_match(self):
        # The live data has 'Entree', 'Entrée' and 'entreé'; MySQL groups them as one,
        # so a map written from that list must catch every spelling
        recipes = [{'recipeID': str(n), 'type': t} for n, t in enumerate(['Entree', 'Entrée', 'entreé'])]
        _, after = self.plan_merge(recipes, {'Entree': 'Mains'})
        assert after == {'Mains': 3}

    def test_empty_target_uncategorises(self):
        changes, after = self.plan_merge([{'recipeID': '1', 'type': 'Misc'}], {'Misc': ''})
        assert changes == [('1', 'Misc', '')]
        assert after == {'Uncategorized': 1}
