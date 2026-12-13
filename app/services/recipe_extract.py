"""
Fill in recipes from their source page.

Used by the Add Recipe form's Extract button, by saving a new recipe with only
a link, by the review page for link-only recipes, and by
claude/extract_link_recipes.py. Reads schema.org Recipe JSON-LD, which most
recipe sites publish. Only fields the recipe is missing are filled; nothing
the user typed is overwritten, and the site's own category is never copied
(that is how the category list grew to 177 names).
"""
import json
import re

import requests
from bs4 import BeautifulSoup

from app.models.recipe_model import RecipeModel
from app.services.recipe_utils import parse_ingredient_text
from app.services.url_guard import UnsafeURLError, safe_get

_FILLABLE = ('ingredients', 'directions', 'servings', 'prep_time', 'cook_time')


def is_link_only(recipe: dict) -> bool:
    """A saved link whose ingredients or steps were never filled in."""
    src = (recipe.get('source') or '').strip()
    empty = (None, '', '[]')
    return src.startswith(('http://', 'https://')) and (
        recipe.get('ingredients') in empty or recipe.get('directions') in empty)


def fill_missing(recipe: dict, extracted: dict) -> dict:
    """Return the fields from `extracted` that `recipe` is missing (never overwrites)."""
    current = {
        'ingredients': recipe.get('ingredients_list') or [],
        'directions': recipe.get('directions_list') or [],
        'servings': recipe.get('servings'),
        'prep_time': recipe.get('prep_time'),
        'cook_time': recipe.get('cook_time'),
    }
    changes = {k: extracted[k] for k in _FILLABLE if not current[k] and extracted.get(k)}
    # A recipe saved with only a link is titled with the link until extracted
    if extracted.get('title') and (recipe.get('title') or '').strip() in ('', (recipe.get('source') or '').strip()):
        changes['title'] = extracted['title']
    return changes


def extract_and_save(recipe_id: str, user_id: str, timeout: int = 15) -> tuple[str, str]:
    """
    Fetch the recipe's source page and save a new version with the missing fields.

    Returns (status, message): 'filled', 'no_recipe' (the page has no recipe
    data) or 'failed' (the page could not be fetched). Failures are recorded
    so the review page can list them separately; a success clears that.
    """
    recipe = RecipeModel.get_recipe(recipe_id, user_id)
    if not recipe:
        return 'failed', 'Recipe not found.'
    try:
        extracted = fetch_recipe(recipe['source'], timeout=timeout)
    except Exception as e:  # noqa: BLE001 — any fetch/parse error is reported, not raised
        message = describe_fetch_error(e)
        RecipeModel.record_extract_failure(recipe_id, user_id, message[:500])
        return 'failed', message
    changes = fill_missing(recipe, extracted)
    if not changes.get('ingredients') and not changes.get('directions'):
        RecipeModel.record_extract_failure(recipe_id, user_id, 'No recipe found on the page.')
        return 'no_recipe', 'No recipe found on the page.'
    data = dict(recipe, ingredients=recipe['ingredients_list'], directions=recipe['directions_list'])
    data.update(changes)
    RecipeModel.update_recipe(recipe_id, user_id, data)
    if extracted.get('images') and not RecipeModel.get_images(recipe_id, user_id):
        RecipeModel.add_image(recipe_id, user_id, extracted['images'][0])
    RecipeModel.clear_extract_failure(recipe_id, user_id)
    return 'filled', (f"{len(changes.get('ingredients', []))} ingredients, "
                      f"{len(changes.get('directions', []))} steps")


def describe_fetch_error(e: Exception) -> str:
    """A short reason a person can act on, instead of a urllib3 traceback line."""
    if isinstance(e, requests.HTTPError) and e.response is not None:
        code = e.response.status_code
        if code in (401, 403):
            return f'The site blocked the request ({code}).'
        if code in (404, 410):
            return f'The page no longer exists ({code}).'
        return f'The site returned an error ({code}).'
    if isinstance(e, requests.Timeout):
        return 'The site took too long to answer.'
    if isinstance(e, requests.ConnectionError):
        return "Couldn't reach the site."
    if isinstance(e, UnsafeURLError):
        return str(e)
    return f'Could not read the page ({type(e).__name__}).'


def fetch_recipe(url: str, timeout: int = 15) -> dict:
    """Read a page's schema.org Recipe JSON-LD; falls back to og:title / og:image."""
    headers = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'}
    r = safe_get(url, headers=headers, timeout=timeout)
    r.raise_for_status()
    soup = BeautifulSoup(r.content, 'html.parser')

    for script in soup.find_all('script', {'type': 'application/ld+json'}):
        try:
            raw = json.loads(script.string or '')
        except (json.JSONDecodeError, AttributeError):
            continue
        # Unwrap @graph arrays
        if isinstance(raw, dict) and '@graph' in raw:
            raw = raw['@graph']
        candidates = raw if isinstance(raw, list) else [raw]
        for node in candidates:
            types = node.get('@type') if isinstance(node, dict) else None
            if types == 'Recipe' or (isinstance(types, list) and 'Recipe' in types):
                return parse_jsonld(node)

    # Fallback: Open Graph title + image only
    result = {}
    og = soup.find('meta', {'property': 'og:title'})
    if og:
        result['title'] = og.get('content', '').strip()
    og_img = soup.find('meta', {'property': 'og:image'})
    if og_img:
        result['images'] = [og_img.get('content', '').strip()]
    return result


def parse_jsonld(data: dict) -> dict:
    result = {'title': (data.get('name') or '').strip()}

    yield_val = data.get('recipeYield')
    if yield_val:
        if isinstance(yield_val, list):
            yield_val = yield_val[0] if yield_val else ''
        result['servings'] = str(yield_val).strip()

    if data.get('prepTime'):
        result['prep_time'] = iso_duration(data['prepTime'])
    if data.get('cookTime'):
        result['cook_time'] = iso_duration(data['cookTime'])

    raw_ing = data.get('recipeIngredient')
    if raw_ing:
        parsed = [parse_ingredient_text(str(i)) for i in raw_ing if str(i).strip()]
        result['ingredients'] = [p for p in parsed if p]

    raw_instr = data.get('recipeInstructions')
    if raw_instr:
        directions = []
        if isinstance(raw_instr, str):
            directions = [raw_instr.strip()]
        elif isinstance(raw_instr, list):
            for step in raw_instr:
                if isinstance(step, str):
                    directions.append(step.strip())
                elif isinstance(step, dict) and step.get('itemListElement'):
                    # HowToSection: a named group of HowToSteps
                    directions.extend((sub.get('text') or '').strip() if isinstance(sub, dict) else str(sub).strip()
                                      for sub in step['itemListElement'])
                elif isinstance(step, dict):
                    directions.append((step.get('text') or '').strip())
        result['directions'] = [d for d in directions if d]

    raw_img = data.get('image')
    if raw_img:
        if isinstance(raw_img, str):
            imgs = [raw_img]
        elif isinstance(raw_img, list):
            imgs = [i if isinstance(i, str) else (i.get('url') or '') for i in raw_img]
        elif isinstance(raw_img, dict):
            imgs = [raw_img.get('url') or '']
        else:
            imgs = []
        result['images'] = [i.strip() for i in imgs if i and i.strip()]

    cat = data.get('recipeCategory')
    if cat:
        if isinstance(cat, list):
            cat = cat[0] if cat else ''
        result['type'] = str(cat).strip()

    return result


def iso_duration(s: str) -> str:
    m = re.match(r'PT(?:(\d+)H)?(?:(\d+)M)?', str(s))
    if not m:
        return str(s)
    h, mins = m.group(1), m.group(2)
    parts = []
    if h:
        parts.append(f'{h}h')
    if mins:
        parts.append(f'{mins}m')
    return ' '.join(parts) or str(s)
