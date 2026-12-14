import json
import uuid

from app.services.database import db_manager

_CURRENT_RECIPE_SQL = """
    SELECT r.recipeID, r.title, r.type, r.servings, r.prep_time, r.cook_time,
           r.source, r.ingredients, r.directions, r.notes,
           r.favorite, r.want_to_try, r.archived, r.position, r.created
    FROM recipe r
    WHERE r.userID = %s
      AND r.id = (SELECT MAX(r2.id) FROM recipe r2 WHERE r2.recipeID = r.recipeID)
      AND r.title IS NOT NULL
"""

_INSERT_COLS = """(recipeID, userID, title, source, type, servings, prep_time, cook_time,
            ingredients, directions, notes, position, favorite, want_to_try, archived, created, created_by)"""

_SELECT_COLS = """recipeID, userID, title, source, type, servings, prep_time, cook_time,
                 ingredients, directions, notes, position, favorite, want_to_try, archived, NOW(), created_by"""


class RecipeModel:

    @staticmethod
    def get_recipes(user_id: str) -> list[dict]:
        return db_manager.execute_query(
            _CURRENT_RECIPE_SQL + " AND r.archived = 0 ORDER BY r.type, r.position, r.created",
            (user_id,),
        )

    @staticmethod
    def get_all_recipes(user_id: str) -> list[dict]:
        """Current version of every recipe, archived included (newest first)."""
        return db_manager.execute_query(
            _CURRENT_RECIPE_SQL + " ORDER BY r.created DESC",
            (user_id,),
        )

    @staticmethod
    def get_archived_recipes(user_id: str) -> list[dict]:
        return db_manager.execute_query(
            _CURRENT_RECIPE_SQL + " AND r.archived = 1 ORDER BY r.type, r.title",
            (user_id,),
        )

    @staticmethod
    def get_types(user_id: str) -> list[str]:
        """Distinct categories in use on current recipes, for the form's suggestion list."""
        rows = db_manager.execute_query(
            "SELECT DISTINCT TRIM(c.type) AS type FROM (" + _CURRENT_RECIPE_SQL + ") c"
            " WHERE c.type IS NOT NULL AND TRIM(c.type) <> '' ORDER BY type",
            (user_id,),
        )
        return [r['type'] for r in rows]

    @staticmethod
    def get_recipe(recipe_id: str, user_id: str) -> dict | None:
        recipe = db_manager.execute_one(
            _CURRENT_RECIPE_SQL + " AND r.recipeID = %s",
            (user_id, recipe_id),
        )
        if not recipe:
            return None
        recipe['ingredients_list'] = json.loads(recipe['ingredients']) if recipe.get('ingredients') else []
        recipe['directions_list'] = json.loads(recipe['directions']) if recipe.get('directions') else []
        return recipe

    @staticmethod
    def create_recipe(user_id: str, data: dict) -> str:
        recipe_id = str(uuid.uuid4())
        _insert_recipe_row(recipe_id, user_id, data)
        return recipe_id

    @staticmethod
    def update_recipe(recipe_id: str, user_id: str, data: dict) -> None:
        _insert_recipe_row(recipe_id, user_id, data)

    @staticmethod
    def delete_recipe(recipe_id: str, user_id: str) -> None:
        db_manager.execute_insert(
            """INSERT INTO recipe (recipeID, userID, title, created)
               VALUES (%s, %s, NULL, NOW())""",
            (recipe_id, user_id),
        )

    @staticmethod
    def toggle_favorite(recipe_id: str, user_id: str) -> bool | None:
        row = db_manager.execute_one(
            """SELECT id, favorite FROM recipe
               WHERE recipeID = %s AND userID = %s AND title IS NOT NULL
               ORDER BY id DESC LIMIT 1""",
            (recipe_id, user_id),
        )
        if not row:
            return None
        new_val = 0 if row['favorite'] else 1
        db_manager.execute_insert(
            f"INSERT INTO recipe {_INSERT_COLS} SELECT {_SELECT_COLS.replace('favorite', '%s', 1)} FROM recipe WHERE id = %s",
            (new_val, row['id']),
        )
        return bool(new_val)

    @staticmethod
    def toggle_want_to_try(recipe_id: str, user_id: str) -> bool | None:
        row = db_manager.execute_one(
            """SELECT id, want_to_try FROM recipe
               WHERE recipeID = %s AND userID = %s AND title IS NOT NULL
               ORDER BY id DESC LIMIT 1""",
            (recipe_id, user_id),
        )
        if not row:
            return None
        new_val = 0 if row['want_to_try'] else 1
        db_manager.execute_insert(
            f"INSERT INTO recipe {_INSERT_COLS} SELECT {_SELECT_COLS.replace('want_to_try', '%s', 1)} FROM recipe WHERE id = %s",
            (new_val, row['id']),
        )
        return bool(new_val)

    @staticmethod
    def toggle_archive(recipe_id: str, user_id: str) -> bool | None:
        row = db_manager.execute_one(
            """SELECT id, archived FROM recipe
               WHERE recipeID = %s AND userID = %s AND title IS NOT NULL
               ORDER BY id DESC LIMIT 1""",
            (recipe_id, user_id),
        )
        if not row:
            return None
        new_val = 0 if row['archived'] else 1
        db_manager.execute_insert(
            f"INSERT INTO recipe {_INSERT_COLS} SELECT {_SELECT_COLS.replace('archived', '%s', 1)} FROM recipe WHERE id = %s",
            (new_val, row['id']),
        )
        return bool(new_val)

    @staticmethod
    def search_recipes(user_id: str, query: str) -> list[dict]:
        q = f'%{query}%'
        return db_manager.execute_query(
            _CURRENT_RECIPE_SQL + """
              AND r.archived = 0
              AND (r.title LIKE %s
                   OR r.notes LIKE %s
                   OR r.source LIKE %s
                   OR r.ingredients LIKE %s)
              ORDER BY r.type, r.title
            """,
            (user_id, q, q, q, q),
        )

    @staticmethod
    def get_images(recipe_id: str, user_id: str) -> list[dict]:
        return db_manager.execute_query(
            "SELECT imageID, url, caption, position FROM recipe_image WHERE recipeID = %s AND userID = %s ORDER BY position, id",
            (recipe_id, user_id),
        )

    @staticmethod
    def add_image(recipe_id: str, user_id: str, url: str, caption: str = '') -> str:
        image_id = str(uuid.uuid4())
        max_pos = db_manager.execute_one(
            "SELECT COALESCE(MAX(position), 0) AS m FROM recipe_image WHERE recipeID = %s AND userID = %s",
            (recipe_id, user_id),
        )
        position = (max_pos['m'] if max_pos else 0) + 1
        db_manager.execute_insert(
            "INSERT INTO recipe_image (imageID, recipeID, userID, url, caption, position, created) VALUES (%s,%s,%s,%s,%s,%s,NOW())",
            (image_id, recipe_id, user_id, url, caption or None, position),
        )
        return image_id

    @staticmethod
    def delete_image(image_id: str, user_id: str) -> dict | None:
        row = db_manager.execute_one(
            "SELECT imageID, url FROM recipe_image WHERE imageID = %s AND userID = %s",
            (image_id, user_id),
        )
        if row:
            db_manager.execute_update(
                "DELETE FROM recipe_image WHERE imageID = %s AND userID = %s",
                (image_id, user_id),
            )
        return row

    @staticmethod
    def get_unextracted(user_id: str) -> list[dict]:
        """Unarchived recipes saved as a link with no ingredients or no steps, with any earlier extraction failure."""
        return db_manager.execute_query(
            "SELECT c.*, f.reason AS extract_reason, f.error AS extract_error, f.created AS extract_failed"
            " FROM (" + _CURRENT_RECIPE_SQL + ") c"
            " LEFT JOIN recipe_extract_failure f ON f.recipeID = c.recipeID"
            " WHERE c.archived = 0"
            "   AND (c.source LIKE 'http://%%' OR c.source LIKE 'https://%%')"
            "   AND (c.ingredients IS NULL OR c.ingredients IN ('', '[]')"
            "        OR c.directions IS NULL OR c.directions IN ('', '[]'))"
            " ORDER BY c.created DESC",
            (user_id,),
        )

    @staticmethod
    def record_extract_failure(recipe_id: str, user_id: str, reason: str, error: str) -> None:
        db_manager.execute_insert(
            """INSERT INTO recipe_extract_failure (recipeID, userID, reason, error, created)
               VALUES (%s, %s, %s, %s, NOW())
               ON DUPLICATE KEY UPDATE reason = VALUES(reason), error = VALUES(error), created = NOW()""",
            (recipe_id, user_id, reason, error[:500]),
        )

    @staticmethod
    def set_archived(recipe_ids: list[str], user_id: str) -> int:
        """Archive each listed recipe that isn't already (new insert-only row per recipe)."""
        done = 0
        for recipe_id in recipe_ids:
            row = db_manager.execute_one(
                """SELECT id, title, archived FROM recipe
                   WHERE recipeID = %s AND userID = %s ORDER BY id DESC LIMIT 1""",
                (recipe_id, user_id),
            )
            if not row or row['title'] is None or row['archived']:
                continue  # missing, deleted, or already archived
            db_manager.execute_insert(
                f"INSERT INTO recipe {_INSERT_COLS} SELECT {_SELECT_COLS.replace('archived', '1', 1)} FROM recipe WHERE id = %s",
                (row['id'],),
            )
            done += 1
        return done

    @staticmethod
    def clear_extract_failure(recipe_id: str, user_id: str) -> None:
        db_manager.execute_update(
            "DELETE FROM recipe_extract_failure WHERE recipeID = %s AND userID = %s",
            (recipe_id, user_id),
        )

    @staticmethod
    def get_extract_failures(user_id: str) -> dict[str, dict]:
        """recipeID -> {reason, error} for recipes extraction couldn't fill in."""
        rows = db_manager.execute_query(
            "SELECT recipeID, reason, error FROM recipe_extract_failure WHERE userID = %s",
            (user_id,),
        )
        return {r['recipeID']: r for r in rows}

    @staticmethod
    def find_by_source(user_id: str, source_url: str) -> dict | None:
        """The current recipe saved from this link, if any (newest first)."""
        row = db_manager.execute_one(
            _CURRENT_RECIPE_SQL + " AND r.source = %s ORDER BY r.created DESC LIMIT 1",
            (user_id, source_url),
        )
        return RecipeModel.get_recipe(row['recipeID'], user_id) if row else None

    @staticmethod
    def source_exists(user_id: str, source_url: str) -> bool:
        row = db_manager.execute_one(
            _CURRENT_RECIPE_SQL + " AND r.source = %s",
            (user_id, source_url),
        )
        return row is not None


def _insert_recipe_row(recipe_id: str, user_id: str, data: dict) -> None:
    db_manager.execute_insert(
        f"INSERT INTO recipe {_INSERT_COLS} VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW(),%s)",
        (
            recipe_id,
            user_id,
            data.get('title') or None,
            data.get('source') or None,
            data.get('type') or None,
            data.get('servings') or None,
            data.get('prep_time') or None,
            data.get('cook_time') or None,
            json.dumps(data.get('ingredients') or []),
            json.dumps(data.get('directions') or []),
            data.get('notes') or None,
            int(data.get('position') or 0),
            int(data.get('favorite') or 0),
            int(data.get('want_to_try') or 0),
            int(data.get('archived') or 0),
            user_id,
        ),
    )
