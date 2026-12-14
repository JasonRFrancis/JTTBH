"""
Fill in recipes that were saved as just a link.

Same logic as the Recipes > "saved links to extract" page (see
app/services/recipe_extract.py), for doing all of them in one go from the
server. For every current recipe whose source is an http(s) URL and which has
no ingredients or no steps, read the page's schema.org Recipe JSON-LD and save
a new version with the missing fields. Nothing already filled in is
overwritten and the category is left alone. Pages that can't be read are
recorded, so they show under "Couldn't be read" on the review page and are
skipped next time (pass --retry-failed to try them again).

Usage:
    python claude/extract_link_recipes.py --dry-run [--user-id UUID] [--limit N] [--delay SECONDS]
    python claude/extract_link_recipes.py [--user-id UUID] [--retry-failed]
"""

import argparse
import os
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--user-id', help='Limit to one user UUID')
    parser.add_argument('--limit', type=int, default=0, help='Stop after N recipes (0 = all)')
    parser.add_argument('--delay', type=float, default=1.0, help='Seconds between page fetches')
    parser.add_argument('--retry-failed', action='store_true', help='Also retry pages that failed before')
    args = parser.parse_args()

    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

    from app import create_app
    from app.models.recipe_model import RecipeModel
    from app.services.database import db_manager
    from app.services.recipe_extract import REASONS, classify_fetch_error, extract_and_save, fetch_recipe, fill_missing

    app = create_app()
    with app.app_context():
        if args.user_id:
            user_ids = [args.user_id]
        else:
            user_ids = [r['userID'] for r in db_manager.execute_query("SELECT userID FROM user", ())]

        candidates = [
            (user_id, r['recipeID'], r['title'], r['source'])
            for user_id in user_ids
            for r in RecipeModel.get_unextracted(user_id)
            if args.retry_failed or not r['extract_reason']
        ]
        if args.limit:
            candidates = candidates[:args.limit]
        print(f'{len(candidates)} link-only or incomplete recipes to try.\n')

        counts = Counter()
        problems = []
        for n, (user_id, recipe_id, title, url) in enumerate(candidates, 1):
            print(f'[{n}/{len(candidates)}] {title[:60]}')
            if args.dry_run:
                # Read the page but write nothing, not even the failure record
                try:
                    extracted = fetch_recipe(url)
                    recipe = RecipeModel.get_recipe(recipe_id, user_id)
                    changes = fill_missing(recipe, extracted)
                    # Count what the recipe would end up with: some already have ingredients and only lack steps
                    n_ing = len(changes.get('ingredients') or recipe['ingredients_list'])
                    n_dir = len(changes.get('directions') or recipe['directions_list'])
                    found_new = changes.get('ingredients') or changes.get('directions')
                    status = 'not_recipe' if not found_new else 'partial' if not (n_ing and n_dir) else 'filled'
                    message = (f'{n_ing} ingredients, {n_dir} steps'
                               + (' from an archived copy' if extracted.get('from_archive') else '')
                               if status != 'not_recipe' else 'No recipe found on the page.')
                except Exception as e:  # noqa: BLE001
                    status, message = classify_fetch_error(e)
            else:
                status, message = extract_and_save(recipe_id, user_id)
            counts[status] += 1
            print(f"    {'(dry) ' if args.dry_run else ''}{status}: {message[:100]}")
            if status != 'filled':
                problems.append((status, title, url))
            time.sleep(args.delay)

        print(f'\n{"DRY RUN — " if args.dry_run else ""}Done.')
        print(f"  Filled in:  {counts['filled']}")
        for reason, label in REASONS.items():
            print(f"  {label}: {counts[reason]}")
        if problems:
            print('\nNeeds a manual look (also listed on the Recipes review page):')
            for status, title, url in problems:
                print(f'  [{status}]  {title[:60]}\n               {url}')


if __name__ == '__main__':
    main()
