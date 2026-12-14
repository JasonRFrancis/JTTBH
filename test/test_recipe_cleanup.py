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

from app.services.recipe_extract import fill_missing, is_link_only, parse_jsonld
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
        assert parse_jsonld(data)['directions'] == ['Mix.', 'Chill.', 'Bake.']


class TestFillMissing:
    def test_fills_only_empty_fields(self):
        recipe = {'ingredients_list': [], 'directions_list': ['My own step'], 'servings': '4',
                  'prep_time': None, 'cook_time': None}
        extracted = {'ingredients': [{'item': 'x'}], 'directions': ['Site step'], 'servings': '6',
                     'prep_time': '10m', 'type': 'Main Course'}
        assert fill_missing(recipe, extracted) == {
            'ingredients': [{'item': 'x'}], 'prep_time': '10m'}

    def test_link_title_replaced_by_page_title(self):
        # A recipe saved with only a link is titled with the URL until extracted
        recipe = {'title': 'https://x.com/r', 'source': 'https://x.com/r', 'ingredients_list': [], 'directions_list': []}
        assert fill_missing(recipe, {'title': 'Onion Tart', 'directions': ['a']})['title'] == 'Onion Tart'
        named = dict(recipe, title='Mum’s tart')
        assert 'title' not in fill_missing(named, {'title': 'Onion Tart', 'directions': ['a']})

    def test_never_imports_site_category(self):
        recipe = {'ingredients_list': [], 'directions_list': []}
        assert 'type' not in fill_missing(recipe, {'type': 'Weeknight Dinner', 'directions': ['a']})


class TestIsLinkOnly:
    def test_link_with_no_steps_needs_extracting(self):
        assert is_link_only({'source': 'https://x.com/r', 'ingredients': '[{"item":"a"}]', 'directions': '[]'})

    def test_filled_or_non_link_recipes_do_not(self):
        assert not is_link_only({'source': 'https://x.com/r', 'ingredients': '[{"item":"a"}]', 'directions': '["b"]'})
        assert not is_link_only({'source': "Grandma's card", 'ingredients': '[]', 'directions': '[]'})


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
        assert after == {'Mains': 2, 'Desserts': 1, 'Other': 1}

    def test_accented_spellings_match(self):
        # The live data has 'Entree', 'Entrée' and 'entreé'; MySQL groups them as one,
        # so a map written from that list must catch every spelling
        recipes = [{'recipeID': str(n), 'type': t} for n, t in enumerate(['Entree', 'Entrée', 'entreé'])]
        _, after = self.plan_merge(recipes, {'Entree': 'Mains'})
        assert after == {'Mains': 3}

    def test_empty_target_uncategorises(self):
        changes, after = self.plan_merge([{'recipeID': '1', 'type': 'Misc'}], {'Misc': ''})
        assert changes == [('1', 'Misc', '')]
        assert after == {'Other': 1}


class TestExtractAndSave:
    """The review page and new-recipe save both go through extract_and_save."""

    @pytest.fixture
    def model(self, monkeypatch):
        import app.services.recipe_extract as ex
        calls = {'saved': None, 'failure': None, 'cleared': False, 'image': None}
        recipe = {'recipeID': 'r1', 'title': 'Tart', 'source': 'https://x.com/tart', 'type': 'Desserts',
                  'servings': '8', 'prep_time': None, 'cook_time': None, 'notes': 'mine',
                  'ingredients_list': [], 'directions_list': [], 'favorite': 1}
        m = ex.RecipeModel
        monkeypatch.setattr(m, 'get_recipe', staticmethod(lambda rid, uid: dict(recipe)))
        monkeypatch.setattr(m, 'update_recipe', staticmethod(lambda rid, uid, data: calls.__setitem__('saved', data)))
        monkeypatch.setattr(m, 'record_extract_failure', staticmethod(lambda rid, uid, reason, err: calls.__setitem__('failure', (reason, err))))
        monkeypatch.setattr(m, 'clear_extract_failure', staticmethod(lambda rid, uid: calls.__setitem__('cleared', True)))
        monkeypatch.setattr(m, 'get_images', staticmethod(lambda rid, uid: []))
        monkeypatch.setattr(m, 'add_image', staticmethod(lambda rid, uid, url: calls.__setitem__('image', url)))
        return ex, calls

    def test_fills_gaps_keeps_user_fields_and_clears_old_failure(self, model, monkeypatch):
        ex, calls = model
        monkeypatch.setattr(ex, 'fetch_recipe', lambda url, timeout=15: {
            'title': 'Site Tart', 'servings': '4', 'type': 'Weeknight', 'images': ['https://x.com/t.jpg'],
            'ingredients': [{'amount': '1', 'unit': 'cup', 'item': 'flour', 'note': ''}], 'directions': ['Bake.']})
        status, _ = ex.extract_and_save('r1', 'u1')
        saved = calls['saved']
        assert status == 'filled'
        assert saved['directions'] == ['Bake.'] and saved['ingredients'][0]['item'] == 'flour'
        assert (saved['title'], saved['servings'], saved['type'], saved['notes'], saved['favorite']) == \
            ('Tart', '8', 'Desserts', 'mine', 1)
        assert calls['cleared'] and calls['image'] == 'https://x.com/t.jpg'

    def test_unreadable_page_is_recorded_not_saved(self, model, monkeypatch):
        # Recorded so the review page lists it apart and the batch button doesn't retry it forever
        ex, calls = model

        def blocked(url, timeout=15):
            resp = ex.requests.Response()
            resp.status_code = 403
            raise ex.requests.HTTPError(response=resp)
        monkeypatch.setattr(ex, 'fetch_recipe', blocked)
        assert ex.extract_and_save('r1', 'u1')[0] == 'blocked'
        assert calls['saved'] is None
        assert calls['failure'] == ('blocked', 'The site blocked the request (403). No archived copy either.')

    def test_page_without_recipe_is_recorded(self, model, monkeypatch):
        ex, calls = model
        monkeypatch.setattr(ex, 'fetch_recipe', lambda url, timeout=15: {'title': 'Blog post'})
        assert ex.extract_and_save('r1', 'u1')[0] == 'not_recipe'
        assert calls['saved'] is None and calls['failure'][0] == 'not_recipe'

    def test_steps_without_ingredients_saved_but_flagged(self, model, monkeypatch):
        # The Arayes case: keep the 9 steps, but leave it on the review page as partial
        ex, calls = model
        monkeypatch.setattr(ex, 'fetch_recipe', lambda url, timeout=15: {'directions': ['a', 'b']})
        status, message = ex.extract_and_save('r1', 'u1')
        assert status == 'partial' and calls['saved']['directions'] == ['a', 'b']
        assert calls['failure'][0] == 'partial' and message == 'Saved the steps, but the page had no ingredients.'
        assert not calls['cleared']


class TestPageParsing:
    """Pages from Jason's dry run that the first extractor missed."""

    def test_recipe_card_html_supplies_missing_ingredients(self):
        # JSON-LD with steps only, ingredients only in the WP Recipe Maker card
        html = '''<script type="application/ld+json">{"@type":"Recipe","name":"Arayes",
          "recipeInstructions":[{"@type":"HowToStep","text":"Mix."},{"@type":"HowToStep","text":"Grill."}]}</script>
          <ul><li class="wprm-recipe-ingredient">1 lb ground beef</li><li class="wprm-recipe-ingredient">4 pitas</li></ul>'''
        from app.services.recipe_extract import parse_recipe_html
        r = parse_recipe_html(html)
        assert r['directions'] == ['Mix.', 'Grill.']
        assert [(i['amount'], i['unit'], i['item']) for i in r['ingredients']] == [('1', 'lb', 'ground beef'), ('4', '', 'pitas')]

    def test_microdata_page_without_json_ld(self):
        html = '''<div itemscope itemtype="http://schema.org/Recipe"><h1 itemprop="name">Rice</h1>
          <span itemprop="ingredients">2 cups rice</span><span itemprop="ingredients">1 tsp salt</span>
          <ol itemprop="recipeInstructions"><li>Rinse.</li><li>Cook.</li></ol></div>'''
        from app.services.recipe_extract import parse_recipe_html
        r = parse_recipe_html(html)
        assert len(r['ingredients']) == 2 and r['directions'] == ['Rinse.', 'Cook.']

    def test_older_ingredients_key_and_nested_recipe(self):
        html = '''<script type="application/ld+json">{"@type":"WebPage","mainEntity":
          {"@type":"Recipe","ingredients":["1 cup flour"],"recipeInstructions":"Mix.\nBake."}}</script>'''
        from app.services.recipe_extract import parse_recipe_html
        r = parse_recipe_html(html)
        assert r['ingredients'][0]['item'] == 'flour' and r['directions'] == ['Mix.', 'Bake.']

    def test_dead_page_falls_back_to_archive_copy(self, monkeypatch):
        import app.services.recipe_extract as ex
        page = '<script type="application/ld+json">{"@type":"Recipe","recipeIngredient":["1 egg"],"recipeInstructions":["Boil."]}</script>'

        class Resp:
            def __init__(self, status, content=b'', data=None):
                self.status_code, self.content, self._data = status, content, data
            def raise_for_status(self):
                if self.status_code >= 400:
                    raise ex.requests.HTTPError(response=self)
            def json(self):
                return self._data

        def fake_get(url, **kw):
            if url == ex._WAYBACK_LOOKUP:
                return Resp(200, data={'archived_snapshots': {'closest': {'available': True, 'timestamp': '20160101'}}})
            if url.startswith('https://web.archive.org/web/20160101id_/'):
                return Resp(200, page.encode())
            return Resp(404)
        monkeypatch.setattr(ex, 'safe_get', fake_get)
        r = ex.fetch_recipe('http://www.aducksoven.com/2015/01/gone')
        assert r['from_archive'] and r['directions'] == ['Boil.']

    def test_unresolvable_site_counts_as_dead(self):
        from app.services.recipe_extract import classify_fetch_error
        from app.services.url_guard import UnsafeURLError
        assert classify_fetch_error(UnsafeURLError('Could not resolve www.honeygheeandme.com.'))[0] == 'dead'


class TestPlainTextRecipes:
    """Old blog posts (Bajio Sweet Rice) and text pasted from sites that block the server."""

    def test_blogger_post_with_text_headings(self):
        # Shape of excellenteats.blogspot.com: <br>-separated lines, some items are links
        from app.services.recipe_extract import parse_recipe_html
        html = '''<nav>Home | Recipes</nav><div class="post-body">Just like Cafe Bajio!<br><br>
          <b>Ingredients</b><br>1/2-1 tablespoon vegetable oil<br>1 1/3 cups <a href="/rice">white rice</a><br>
          3 cups chicken broth<br><br><b>Directions</b><br>Put a little oil in the pan.<br><br>
          Add the <a href="/rice">rice</a> and brown it.<br></div><div class="post-footer">Posted by Rachel</div>'''
        r = parse_recipe_html(html)
        assert [(i['amount'], i['unit'], i['item']) for i in r['ingredients']] == [
            ('0.5-1', 'tbsp', 'vegetable oil'), ('1.33333', 'cup', 'white rice'), ('3', 'cup', 'chicken broth')]
        assert r['directions'] == ['Put a little oil in the pan.', 'Add the rice and brown it.']

    def test_article_mentioning_food_is_not_a_recipe(self):
        # '27 Ways to Reduce Stress' must still land in Not a recipe page
        from app.services.recipe_extract import parse_recipe_html
        html = '<article><h1>27 Ways to Reduce Stress</h1><p>Eat ingredients like kale.</p><p>Directions to the park.</p></article>'
        assert not parse_recipe_html(html).get('ingredients')

    def test_steps_stop_at_blog_footer(self):
        from app.services.recipe_extract import parse_recipe_text
        text = 'Ingredients\n1 cup rice\n2 cups water\nDirections\n1. Boil.\n2. Simmer.\nNotes:\nGreat with beans.\nPosted by Rachel'
        assert parse_recipe_text(text)['directions'] == ['Boil.', 'Simmer.']

    def test_pasted_text_without_headings(self):
        from app.services.recipe_extract import parse_recipe_text
        text = '2 lbs chicken thighs\n1 can coconut milk\nJuice of 1 lime\nAdd the coconut milk to the slow cooker.\nCook on LOW 4-6 hours.'
        r = parse_recipe_text(text, lenient=True)
        assert [i['item'] for i in r['ingredients']] == ['chicken thighs', 'coconut milk', 'Juice of 1 lime']
        assert r['directions'] == ['Add the coconut milk to the slow cooker.', 'Cook on LOW 4-6 hours.']

    def test_pasted_title_is_not_an_ingredient(self):
        from app.services.recipe_extract import parse_recipe_text
        r = parse_recipe_text('Crockpot Coconut Lime Chicken\nInstructions\nAdd everything.\nCook on LOW.', lenient=True)
        assert 'ingredients' not in r and r['directions'] == ['Add everything.', 'Cook on LOW.']

    def test_post_without_an_ingredients_heading(self):
        # The real Bajio Sweet Rice post: title line, then the ingredients, then 'Directions'
        from app.services.recipe_extract import parse_recipe_html
        html = '''<div class="post-body"><img src="r.jpg"><br>Original recipe found <a href="#">here</a><br><br>
          BAJIO SWEET RICE<br>1/2-1 tablespoon vegetable oil<br>1/2 of a white onion, chopped<br>
          1/2 bunch fresh cilantro<br>1 1/3 cups white rice<br>3 cups chicken broth<br>1/4-1/2 cup white sugar<br><br>
          <b>Directions</b><br>Put a little oil in bottom of pan.<br><br>Saute chopped onion until translucent.<br></div>'''
        r = parse_recipe_html(html)
        assert len(r['ingredients']) == 6 and r['ingredients'][0]['item'] == 'vegetable oil'
        assert r['directions'] == ['Put a little oil in bottom of pan.', 'Saute chopped onion until translucent.']

    def test_directions_heading_alone_is_not_enough(self):
        # A travel post with 'Directions' to a place must not become a recipe
        from app.services.recipe_extract import parse_recipe_text
        assert parse_recipe_text('Best Trails\nGreat views\nDirections\nTake I-5 north.') == {}


class TestClipPage:
    """Save Recipe bookmarklet: the page's HTML comes from Jason's own browser."""

    @pytest.fixture
    def store(self, monkeypatch):
        import app.services.recipe_extract as ex
        recipes = {}
        m = ex.RecipeModel

        def create(uid, data):
            rid = f'new{len(recipes)}'
            recipes[rid] = dict(recipeID=rid, title=data['title'], source=data['source'], type=None, servings=None,
                                prep_time=None, cook_time=None, notes=None, ingredients_list=[], directions_list=[])
            return rid
        monkeypatch.setattr(m, 'create_recipe', staticmethod(create))
        monkeypatch.setattr(m, 'get_recipe', staticmethod(lambda rid, uid: dict(recipes[rid])))
        monkeypatch.setattr(m, 'find_by_source', staticmethod(
            lambda uid, url: next((dict(r) for r in recipes.values() if r['source'] == url), None)))
        monkeypatch.setattr(m, 'update_recipe', staticmethod(lambda rid, uid, data: recipes[rid].update(
            ingredients_list=data['ingredients'], directions_list=data['directions'], title=data['title'])))
        monkeypatch.setattr(m, 'record_extract_failure', staticmethod(lambda *a: None))
        monkeypatch.setattr(m, 'clear_extract_failure', staticmethod(lambda *a: None))
        monkeypatch.setattr(m, 'get_images', staticmethod(lambda *a: []))
        monkeypatch.setattr(m, 'add_image', staticmethod(lambda *a: None))
        monkeypatch.setattr(ex, 'fetch_recipe', lambda *a, **k: pytest.fail('must not fetch when the browser sent the page'))
        return ex, recipes

    PAGE = ('<script type="application/ld+json">{"@type":"Recipe","name":"Coconut Cilantro Chicken",'
            '"recipeIngredient":["2 lb chicken"],"recipeInstructions":["Cook on LOW."]}</script>')

    def test_new_page_creates_a_filled_recipe(self, store):
        ex, recipes = store
        status, _, rid = ex.clip_page('u1', 'https://x.com/c', 'Coconut... | Site', self.PAGE)
        assert status == 'filled' and recipes[rid]['title'] == 'Coconut Cilantro Chicken'
        assert recipes[rid]['directions_list'] == ['Cook on LOW.']

    def test_saved_link_is_filled_not_duplicated(self, store):
        # The blocked fitslowcookerqueen recipe already exists as a link: fill that one
        ex, recipes = store
        recipes['old'] = dict(recipeID='old', title='Slow Cooker Coconut Cilantro Chicken', source='https://x.com/c',
                              type='Mains', servings=None, prep_time=None, cook_time=None, notes=None,
                              ingredients_list=[{'item': 'chicken'}], directions_list=[])
        status, _, rid = ex.clip_page('u1', 'https://x.com/c', '', self.PAGE)
        assert rid == 'old' and len(recipes) == 1 and status == 'filled'
        assert recipes['old']['ingredients_list'] == [{'item': 'chicken'}]  # kept, not replaced
        assert recipes['old']['title'] == 'Slow Cooker Coconut Cilantro Chicken'

    def test_page_without_recipe_is_saved_as_link_for_later(self, store):
        ex, recipes = store
        status, message, rid = ex.clip_page('u1', 'https://x.com/blog', 'A blog post', '<p>Hello</p>')
        assert status == 'not_recipe' and recipes[rid]['source'] == 'https://x.com/blog'
        assert 'add by hand' in message
