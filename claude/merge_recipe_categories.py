"""
List recipe categories, or merge them down using a mapping file.

    python claude/merge_recipe_categories.py --list [--user-id UUID]
    python claude/merge_recipe_categories.py --map categories.json --dry-run [--user-id UUID]
    python claude/merge_recipe_categories.py --map categories.json [--user-id UUID]

categories.json maps each old category to the one it should become; names are
matched ignoring case, accents and surrounding spaces. Categories not in the file are
left as they are. Use "" to leave a recipe uncategorised.

    {"Chicken": "Mains", "Beef": "Mains", "Cookies": "Desserts", "Cake": "Desserts"}

Archived recipes are included. Each change writes a new recipe row (the table
is insert-only), so the old category stays in history. The run stops before
writing if the result would still have more than --max categories (default 12).
"""

import argparse
import json
import os
import sys
import unicodedata
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))


def _key(name) -> str:
    # Ignore case and accents, like the database's collation: 'Entrée' == 'entree'
    decomposed = unicodedata.normalize('NFKD', (name or '').strip().lower())
    return ''.join(ch for ch in decomposed if not unicodedata.combining(ch))


def plan_merge(recipes: list[dict], mapping: dict[str, str]) -> tuple[list[tuple[str, str, str]], Counter]:
    """Return ([(recipeID, old_type, new_type), ...] for recipes that change, counts of categories after)."""
    lookup = {_key(k): (v or '').strip() for k, v in mapping.items()}
    changes, after = [], Counter()
    for r in recipes:
        old = (r.get('type') or '').strip()
        new = lookup.get(_key(old), old)
        if new != (r.get('type') or ''):
            changes.append((r['recipeID'], old, new))
        after[new or 'Uncategorized'] += 1
    return changes, after


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--user-id', help='JTTBH userID (prompts if omitted)')
    parser.add_argument('--list', action='store_true', help='Show categories and counts, change nothing')
    parser.add_argument('--map', help='JSON file of {"old": "new"} category names')
    parser.add_argument('--max', type=int, default=12, help='Refuse to write if more categories than this remain')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    if not args.list and not args.map:
        parser.error('give --list or --map FILE')

    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

    from app import create_app
    from app.models.recipe_model import RecipeModel
    from app.services.database import db_manager

    app = create_app()
    with app.app_context():
        user_id = args.user_id
        if not user_id:
            users = db_manager.execute_query("SELECT userID, username FROM user ORDER BY username", ())
            for i, u in enumerate(users):
                print(f"  {i+1}. {u['username']} ({u['userID']})")
            user_id = users[int(input('Enter number: ').strip()) - 1]['userID']

        recipes = RecipeModel.get_all_recipes(user_id)

        if args.list:
            counts = Counter((r.get('type') or '').strip() or 'Uncategorized' for r in recipes)
            print(f'{len(counts)} categories across {len(recipes)} recipes:\n')
            for name, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower())):
                print(f'  {n:5}  {name}')
            return

        with open(args.map) as f:
            mapping = json.load(f)
        changes, after = plan_merge(recipes, mapping)

        print(f'{len(changes)} of {len(recipes)} recipes change category.\n')
        moves = Counter((old or 'Uncategorized', new or 'Uncategorized') for _, old, new in changes)
        for (old, new), n in sorted(moves.items()):
            print(f'  {n:5}  {old}  ->  {new}')
        print(f'\nCategories afterwards ({len(after)}):')
        for name, n in sorted(after.items(), key=lambda kv: (-kv[1], kv[0].lower())):
            print(f'  {n:5}  {name}')

        if len(after) > args.max:
            print(f'\nStill {len(after)} categories, more than {args.max}. Add the rest to the map file. Nothing written.')
            sys.exit(1)
        if args.dry_run:
            print('\nDRY RUN — nothing written.')
            return

        for recipe_id, _old, new in changes:
            row = db_manager.execute_one(
                "SELECT MAX(id) AS id FROM recipe WHERE recipeID = %s AND userID = %s", (recipe_id, user_id))
            db_manager.execute_insert("""
                INSERT INTO recipe
                  (recipeID, userID, title, source, type, servings, prep_time, cook_time,
                   ingredients, directions, notes, position, favorite, want_to_try, archived, created, created_by)
                SELECT
                  recipeID, userID, title, source, %s, servings, prep_time, cook_time,
                  ingredients, directions, notes, position, favorite, want_to_try, archived, NOW(), created_by
                FROM recipe WHERE id = %s
            """, (new or None, row['id']))
        print(f'\nDone. {len(changes)} recipes updated.')


if __name__ == '__main__':
    main()
