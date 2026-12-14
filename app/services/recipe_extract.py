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


# Why a link couldn't be filled in. The review page groups by these.
REASONS = {
    'not_recipe': 'Not a recipe page',
    'dead': 'Dead link',
    'blocked': 'Site blocked the request',
    'partial': 'Only part of the recipe found',
    'error': 'Could not read the page',
}


def extract_and_save(recipe_id: str, user_id: str, timeout: int = 15) -> tuple[str, str]:
    """
    Fetch the recipe's source page and save a new version with the missing fields.

    Returns (status, message). status is 'filled', or one of REASONS: for
    those the reason is recorded so the review page lists the recipe under
    it; 'partial' also saves what was found. A full fill clears the record.
    """
    recipe = RecipeModel.get_recipe(recipe_id, user_id)
    if not recipe:
        return 'error', 'Recipe not found.'
    try:
        extracted = fetch_recipe(recipe['source'], timeout=timeout)
    except Exception as e:  # noqa: BLE001 — any fetch/parse error is reported, not raised
        reason, message = classify_fetch_error(e)
        if reason in ('dead', 'blocked'):
            message += ' No archived copy either.'
        RecipeModel.record_extract_failure(recipe_id, user_id, reason, message)
        return reason, message
    return save_extracted(recipe, user_id, extracted)


def save_extracted(recipe: dict, user_id: str, extracted: dict, source_label: str = 'page') -> tuple[str, str]:
    """Save the fields `recipe` is missing from `extracted`; record why if it's still incomplete."""
    recipe_id = recipe['recipeID']
    changes = fill_missing(recipe, extracted)
    if not changes.get('ingredients') and not changes.get('directions'):
        message = f'No recipe found on the {source_label}.'
        RecipeModel.record_extract_failure(recipe_id, user_id, 'not_recipe', message)
        return 'not_recipe', message
    data = dict(recipe, ingredients=recipe['ingredients_list'], directions=recipe['directions_list'])
    data.update(changes)
    RecipeModel.update_recipe(recipe_id, user_id, data)
    if extracted.get('images') and not RecipeModel.get_images(recipe_id, user_id):
        RecipeModel.add_image(recipe_id, user_id, extracted['images'][0])
    found = (f"{len(data['ingredients'])} ingredients, {len(data['directions'])} steps"
             + (' from an archived copy' if extracted.get('from_archive') else ''))
    if not data['ingredients'] or not data['directions']:
        have, missing = ('steps', 'ingredients') if not data['ingredients'] else ('ingredients', 'steps')
        message = f'Saved the {have}, but the {source_label} had no {missing}.'
        RecipeModel.record_extract_failure(recipe_id, user_id, 'partial', message)
        return 'partial', message
    RecipeModel.clear_extract_failure(recipe_id, user_id)
    return 'filled', found


def clip_page(user_id: str, url: str, title: str, html: str | None) -> tuple[str, str, str]:
    """
    Save the recipe on a page the person has open (Save Recipe bookmarklet).

    The bookmarklet sends the page's HTML from their own browser, which gets
    past sites that block the server. A link already saved is filled in rather
    than duplicated. Without HTML, the server fetches the page itself.
    Returns (status, message, recipeID).
    """
    if html:
        extracted = parse_recipe_html(html)
    else:
        try:
            extracted = fetch_recipe(url, timeout=7)
        except Exception:  # noqa: BLE001 — saved as a link and marked to add by hand below
            extracted = {}
    recipe = RecipeModel.find_by_source(user_id, url)
    if recipe and recipe['ingredients_list'] and recipe['directions_list']:
        return 'exists', 'Already saved with its ingredients and steps.', recipe['recipeID']
    if recipe is None:
        recipe_id = RecipeModel.create_recipe(user_id, {
            'title': (extracted.get('title') or title or url).strip()[:500], 'source': url,
        })
        recipe = RecipeModel.get_recipe(recipe_id, user_id)
    status, message = save_extracted(recipe, user_id, extracted)
    if status == 'not_recipe':
        message = 'No recipe found on this page. The link is saved and marked to add by hand.'
    return status, message, recipe['recipeID']


def classify_fetch_error(e: Exception) -> tuple[str, str]:
    """(reason, short message a person can act on) for a failed page fetch."""
    if isinstance(e, requests.HTTPError) and e.response is not None:
        code = e.response.status_code
        if code in (401, 403, 429):
            return 'blocked', f'The site blocked the request ({code}).'
        if code in (404, 410):
            return 'dead', f'The page no longer exists ({code}).'
        return 'error', f'The site returned an error ({code}).'
    if isinstance(e, requests.Timeout):
        return 'blocked', 'The site took too long to answer.'
    if isinstance(e, requests.ConnectionError):
        return 'dead', "Couldn't reach the site."
    if isinstance(e, UnsafeURLError):
        return ('dead' if str(e).startswith('Could not resolve') else 'error'), str(e)
    return 'error', f'Could not read the page ({type(e).__name__}).'


def describe_fetch_error(e: Exception) -> str:
    return classify_fetch_error(e)[1]


# A plain requests User-Agent alone gets a 403 from many recipe blogs' bot
# filters; a full set of browser headers gets through far more of them.
_BROWSER_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9',
    'Upgrade-Insecure-Requests': '1',
}
_WAYBACK_LOOKUP = 'https://archive.org/wayback/available'

# Recipe card plugins and microdata, for pages whose JSON-LD is missing or
# incomplete. Most specific first; the first selector that matches wins.
_INGREDIENT_SELECTORS = (
    '.wprm-recipe-ingredient', '.tasty-recipes-ingredients li', '.mv-create-ingredients li',
    '.easyrecipe .ingredient', '[itemprop="recipeIngredient"]', '[itemprop="ingredients"]',
)
_DIRECTION_SELECTORS = (
    '.wprm-recipe-instruction-text', '.tasty-recipes-instructions li', '.mv-create-instructions li',
    '.easyrecipe .instruction', '[itemprop="recipeInstructions"] li', '[itemprop="recipeInstructions"]',
)


def fetch_recipe(url: str, timeout: int = 15) -> dict:
    """
    Read the recipe on a page: schema.org JSON-LD first, then recipe-card HTML.

    If the page is gone, blocked, or no longer has a recipe, try the newest
    archive.org copy; the result then carries from_archive=True. Raises the
    original fetch error when there is no usable copy either.
    """
    try:
        r = safe_get(url, headers=_BROWSER_HEADERS, timeout=timeout)
        r.raise_for_status()
    except (requests.RequestException, UnsafeURLError) as live_error:
        archived = _fetch_archived(url, timeout)
        if archived and _has_recipe(archived):
            return dict(archived, from_archive=True)
        raise live_error
    result = parse_recipe_html(r.content)
    if not _has_recipe(result):
        archived = _fetch_archived(url, timeout)
        if archived and _has_recipe(archived):
            return dict(archived, from_archive=True)
    return result


def _has_recipe(result: dict) -> bool:
    return bool(result.get('ingredients') or result.get('directions'))


def _fetch_archived(url: str, timeout: int) -> dict | None:
    """The newest archive.org snapshot of `url`, parsed, or None."""
    try:
        r = safe_get(_WAYBACK_LOOKUP, params={'url': url}, timeout=timeout)
        snap = (r.json().get('archived_snapshots') or {}).get('closest') or {}
        if not snap.get('available') or not snap.get('timestamp'):
            return None
        # 'id_' asks for the page as originally captured, without the archive's toolbar
        page = safe_get(f"https://web.archive.org/web/{snap['timestamp']}id_/{url}",
                        headers=_BROWSER_HEADERS, timeout=timeout)
        page.raise_for_status()
        return parse_recipe_html(page.content)
    except (requests.RequestException, UnsafeURLError, ValueError):
        return None


def parse_recipe_html(content) -> dict:
    soup = BeautifulSoup(content, 'html.parser')
    result = {}
    for script in soup.find_all('script', {'type': 'application/ld+json'}):
        try:
            raw = json.loads(script.string or '', strict=False)  # many sites leave raw newlines in strings
        except (json.JSONDecodeError, AttributeError, TypeError):
            continue
        node = _find_recipe_node(raw)
        if node:
            result = parse_jsonld(node)
            break

    # JSON-LD missing or incomplete (e.g. steps but no ingredients): read the recipe card
    if not result.get('ingredients'):
        lines = _select_lines(soup, _INGREDIENT_SELECTORS)
        if lines:
            result['ingredients'] = [parse_ingredient_text(t) for t in lines]
    if not result.get('directions'):
        lines = _select_lines(soup, _DIRECTION_SELECTORS)
        if lines:
            result['directions'] = lines

    # Last resort for plain blog posts: 'Ingredients' and 'Directions' written as text
    if not result.get('ingredients') or not result.get('directions'):
        from_text = parse_recipe_text(_main_text(soup))
        for key in ('ingredients', 'directions'):
            if not result.get(key) and from_text.get(key):
                result[key] = from_text[key]

    if not result.get('title'):
        og = soup.find('meta', {'property': 'og:title'})
        if og and og.get('content'):
            result['title'] = og['content'].strip()
    if not result.get('images'):
        og_img = soup.find('meta', {'property': 'og:image'})
        if og_img and og_img.get('content'):
            result['images'] = [og_img['content'].strip()]
    return result


_INGREDIENTS_HEADING = re.compile(r'^(?:the\s+)?ingredients?\s*:?$', re.I)
_STEPS_HEADING = re.compile(r'^(?:the\s+)?(?:directions?|instructions?|method|preparation|steps)\s*:?$', re.I)
# Where a blog post's recipe ends and its footer, notes or comments begin
_STOP_LINE = re.compile(r'^(?:posted by|notes?:?$|nutrition|comments?\b|share this|labels?:|tags?:|print\b|\d+ comments?)', re.I)
_BULLET = re.compile(r'^(?:[-•*·–]+|\d+[.)]|step\s+\d+[:.]?)\s*', re.I)


def parse_recipe_text(text: str, lenient: bool = False) -> dict:
    """
    Ingredients and steps from plain recipe text, one item per line.

    Strict (pages): needs a 'Directions' / 'Instructions' / 'Method' line,
    with either an 'Ingredients' line before it or a block of lines with
    amounts just above it, so articles that merely mention food aren't
    mistaken for recipes. Lenient (text a person pasted): without
    headings, the opening lines that start with an amount are ingredients and
    the rest are steps.
    """
    lines = [' '.join(line.split()) for line in (text or '').splitlines()]
    lines = [line for line in lines if line]
    ing_at = next((i for i, line in enumerate(lines) if _INGREDIENTS_HEADING.match(line)), None)
    dir_at = next((i for i, line in enumerate(lines)
                   if _STEPS_HEADING.match(line) and (ing_at is None or i > ing_at)), None)
    if ing_at is not None and dir_at is not None:
        ingredients, steps = lines[ing_at + 1:dir_at], lines[dir_at + 1:]
    elif dir_at is not None:
        # No 'Ingredients' line (Bajio Sweet Rice): the ingredients are the block
        # just above 'Directions', read upwards until a line stops looking like one
        start = dir_at
        while start > 0 and _looks_like_ingredient(_BULLET.sub('', lines[start - 1])):
            start -= 1
        block = lines[start:dir_at]
        # Drop a leading recipe title ('BAJIO SWEET RICE') or intro: start at the first amount
        first = next((i for i, line in enumerate(block)
                      if parse_ingredient_text(_BULLET.sub('', line)).get('amount')), len(block))
        ingredients, steps = block[first:], lines[dir_at + 1:]
        with_amount = sum(1 for line in ingredients if parse_ingredient_text(_BULLET.sub('', line)).get('amount'))
        if not lenient and (with_amount < 2 or with_amount * 2 < len(ingredients)):
            return {}
    elif lenient:
        start = ing_at + 1 if ing_at is not None else 0
        body = lines[start:dir_at] if dir_at is not None else lines[start:]
        n = 0
        while n < len(body) and _looks_like_ingredient(_BULLET.sub('', body[n])):
            n += 1
        ingredients = body[:n]
        steps = lines[dir_at + 1:] if dir_at is not None else body[n:]
    else:
        return {}
    for i, line in enumerate(steps):
        if _STOP_LINE.match(line):
            steps = steps[:i]
            break
    ingredients = [_BULLET.sub('', line) for line in ingredients]
    steps = [_BULLET.sub('', line) for line in steps]
    ingredients = [line for line in ingredients if line]
    steps = [line for line in steps if line]
    if not lenient and (len(ingredients) < 2 or not steps or len(ingredients) > 60 or len(steps) > 40):
        return {}
    parsed = [parse_ingredient_text(line) for line in ingredients]
    if lenient and ing_at is None and sum(1 for p in parsed if p.get('amount')) * 2 < len(parsed):
        parsed = []  # mostly no amounts: a pasted title or intro, not an ingredient list
    return {k: v for k, v in (('ingredients', parsed), ('directions', steps)) if v}


def _looks_like_ingredient(line: str) -> bool:
    """'2 cups rice' or 'Juice of 1 lime', not 'Add the rice and stir.'"""
    return bool(parse_ingredient_text(line).get('amount')) or (len(line) <= 50 and not line.endswith('.'))


def _main_text(soup) -> str:
    """The post body's text, one block per line, without scripts, menus or sidebars."""
    for tag in soup(['script', 'style', 'nav', 'header', 'footer', 'aside', 'form', 'noscript']):
        tag.decompose()
    body = soup.select_one('.post-body, .entry-content, .post-content, article, main') or soup.body or soup
    # Break lines only where the page does (<br>, paragraphs, list items), so a line
    # like '1 cup <a>white rice</a>' stays one line instead of splitting at the link
    for br in body.find_all('br'):
        br.replace_with('\n')
    for block in body.find_all(['p', 'div', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'tr', 'blockquote']):
        block.append('\n')
    return body.get_text()


def _find_recipe_node(raw):
    """Depth-first search for a node whose @type is or includes Recipe."""
    if isinstance(raw, list):
        for item in raw:
            found = _find_recipe_node(item)
            if found:
                return found
    elif isinstance(raw, dict):
        types = raw.get('@type')
        if types == 'Recipe' or (isinstance(types, list) and 'Recipe' in types):
            return raw
        for key in ('@graph', 'mainEntity', 'mainEntityOfPage'):
            found = _find_recipe_node(raw.get(key))
            if found:
                return found
    return None


def _select_lines(soup, selectors) -> list[str]:
    for sel in selectors:
        lines = [' '.join(el.get_text(' ', strip=True).split()) for el in soup.select(sel)]
        lines = [t for t in lines if t]
        if lines:
            return lines
    return []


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

    # 'ingredients' is the older schema.org name some sites still use
    raw_ing = data.get('recipeIngredient') or data.get('ingredients')
    if isinstance(raw_ing, str):
        raw_ing = [line for line in raw_ing.splitlines()]
    if raw_ing:
        texts = [(i.get('name') or i.get('text') or '') if isinstance(i, dict) else str(i) for i in raw_ing]
        result['ingredients'] = [parse_ingredient_text(t) for t in texts if t.strip()]

    raw_instr = data.get('recipeInstructions')
    if raw_instr:
        directions = []
        if isinstance(raw_instr, str):
            # Some sites put every step in one string, one per line or as HTML
            text = BeautifulSoup(raw_instr, 'html.parser').get_text('\n')
            directions = [line.strip() for line in text.splitlines()]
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
