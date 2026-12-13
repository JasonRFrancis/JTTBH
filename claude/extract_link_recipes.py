"""
Fill in recipes that were saved as just a link.

For every current recipe whose source is an http(s) URL and which has no
ingredients or no directions, fetch the page, read its schema.org Recipe
JSON-LD (the same extractor the Add Recipe form uses) and save a new version
with the missing fields filled in. Fields that already have a value are never
overwritten, and the category (type) is left alone so imports don't add new
categories. Ingredients are parsed into amount / unit / item / note.

Pages with no Recipe JSON-LD are skipped and listed at the end.

Usage:
    python claude/extract_link_recipes.py --dry-run [--user-id UUID] [--limit N] [--delay SECONDS]
    python claude/extract_link_recipes.py [--user-id UUID]
"""

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

_FILLABLE = ('ingredients', 'directions', 'servings', 'prep_time', 'cook_time')


def fill_missing(recipe: dict, extracted: dict) -> dict:
    """Return the fields from `extracted` that `recipe` is missing (never overwrites)."""
    current = {
        'ingredients': recipe.get('ingredients_list') or [],
        'directions': recipe.get('directions_list') or [],
        'servings': recipe.get('servings'),
        'prep_time': recipe.get('prep_time'),
        'cook_time': recipe.get('cook_time'),
    }
    return {k: extracted[k] for k in _FILLABLE if not current[k] and extracted.get(k)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--user-id', help='Limit to one user UUID')
    parser.add_argument('--limit', type=int, default=0, help='Stop after N recipes (0 = all)')
    parser.add_argument('--delay', type=float, default=1.0, help='Seconds between page fetches')
    args = parser.parse_args()

    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

    from app import create_app
    from app.models.recipe_model import RecipeModel
    from app.routes.recipe import _extract_recipe
    from app.services.database import db_manager

    app = create_app()
    with app.app_context():
        if args.user_id:
            user_ids = [args.user_id]
        else:
            user_ids = [r['userID'] for r in db_manager.execute_query("SELECT userID FROM user", ())]

        candidates = []
        for user_id in user_ids:
            for r in RecipeModel.get_all_recipes(user_id):
                src = (r.get('source') or '').strip()
                if src.startswith(('http://', 'https://')) and (r['ingredients'] in (None, '', '[]') or r['directions'] in (None, '', '[]')):
                    candidates.append((user_id, r['recipeID'], r['title'], src))
        if args.limit:
            candidates = candidates[:args.limit]
        print(f'{len(candidates)} link-only or incomplete recipes to try.\n')

        filled, no_data, failed = [], [], []
        for n, (user_id, recipe_id, title, url) in enumerate(candidates, 1):
            print(f'[{n}/{len(candidates)}] {title[:60]}')
            try:
                extracted = _extract_recipe(url)
            except Exception as e:  # noqa: BLE001 — one bad page must not stop the run
                print(f'    FAILED: {e}')
                failed.append((title, url, str(e)))
                time.sleep(args.delay)
                continue
            time.sleep(args.delay)

            recipe = RecipeModel.get_recipe(recipe_id, user_id)
            changes = fill_missing(recipe, extracted)
            if not changes.get('ingredients') and not changes.get('directions'):
                print('    no recipe found on page')
                no_data.append((title, url))
                continue

            print(f"    {'(dry) ' if args.dry_run else ''}fill: "
                  f"{len(changes.get('ingredients', []))} ingredients, {len(changes.get('directions', []))} steps"
                  + (f", {', '.join(k for k in changes if k not in ('ingredients', 'directions'))}" if len(changes) > 2 else ''))
            filled.append((title, url))
            if args.dry_run:
                continue

            data = dict(recipe, ingredients=recipe['ingredients_list'], directions=recipe['directions_list'])
            data.update(changes)
            RecipeModel.update_recipe(recipe_id, user_id, data)
            if extracted.get('images') and not RecipeModel.get_images(recipe_id, user_id):
                RecipeModel.add_image(recipe_id, user_id, extracted['images'][0])

        print(f'\n{"DRY RUN — " if args.dry_run else ""}Done.')
        print(f'  Filled in:            {len(filled)}')
        print(f'  No recipe on page:    {len(no_data)}')
        print(f'  Fetch failed:         {len(failed)}')
        if no_data or failed:
            print('\nNeeds a manual look:')
            for title, url in no_data:
                print(f'  [no recipe]  {title[:60]}\n               {url}')
            for title, url, err in failed:
                print(f'  [failed]     {title[:60]}\n               {url}  ({err[:80]})')


if __name__ == '__main__':
    main()
