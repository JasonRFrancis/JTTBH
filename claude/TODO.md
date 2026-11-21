# TODO

## Trips (shared preference planner) — built 2026-11-21, not committed

- [x] Migration `migrations/20261121_trip.sql` (trip, trip_participant, trip_event, trip_response + perm row 524288). Applied to the dev DB; applied to prod
- [x] `app/routes/trip.py` owner setup + token participant page; Open-Meteo geocode + weather
- [x] test/test_trip.py (6 passing); test-client E2E on dev (create, links, anon view, add/edit/delete, 403 on other's event, 404 bad token); browser-checked desktop + mobile
- [x] Run migration on prod (confirmed by jason 2026-11-21; migration files removed)

### Skipped for now
- Time-grid layout; multi-day events show only on their start day; no admin-side event editing (delete only)

## Recommendations — built 2026-11-12, not committed

- [x] Migration `migrations/20261112_recommendation.sql` (table + perm row 262144). Applied to the dev DB; applied to prod
- [x] `app/routes/recommendation.py`: public whole-doc and section views, textarea edit, confirm step for renamed headings
- [x] test/test_recommendation.py (5 passing); end-to-end test-client flow verified on dev (keep link, new link, old link 404s)
- [x] Run migration on prod (confirmed by jason 2026-11-21; migration files removed)
- [ ] Add Recommendation (and Recipe/Scripture/Meal, also missing) to admin `PERM_LABELS` so non-admins can be granted it

## Journal templates — built 2026-10-06, not committed

Template markup (one question per line, type in trailing `[brackets]`, `# ` = heading, blank lines ignored):
`Question` → textarea · `[line]` text · `[number]` · `[check]` checkbox · `[a|b|c]` radio

- [x] Migration `migrations/20261006_journal_template.sql` — applied to dev DB; applied to prod
  - `journal_template` (id, userID, body TEXT, created) — insert-only, latest row = current template
  - `journal_entry` (id, entryID, userID, answered DATE, body JSON, created) — insert-only, latest per (userID, answered)
- [x] `parse_template(text) -> list[{type, label, options}]` (pure fn) + test/test_journal_template.py
- [x] Entry JSON is self-describing: `[{"label","type","options","value"}, ...]` — past entries render from their own JSON, so template edits only affect days with no entry yet
- [x] Routes: `GET /journal/template` (textarea + syntax help), `POST /journal/template/update/post`, `POST /journal/entry/update/post`
- [x] journal_index.html: template form above existing day-of-year questions (both kept); footer link "Edit Template"
- [x] SPECIFICATION.md + schema.sql updated; browser-verify on dev
- [x] Run migration on prod (confirmed by jason 2026-11-21; migration files removed)

## Meal / macro tracker (Open Food Facts) — built 2026-09-30, not committed

- [x] Migration `migrations/20261001_meal.sql` (food, meal, meal_item, perm row) — applied to dev DB; applied to prod
- [x] `app/services/off_client.py` (lookup, search, contribute, to_grams)
- [x] `app/models/meal_model.py` (FoodModel, MealModel, recipe_nutrition)
- [x] Recipe links: `foodID`/`grams` in ingredients JSON; nutrition + link pages; detail per-serving line
- [x] `/<username>/meal/…` routes + templates + meal.css; nav + PERM_MEAL 131072
- [x] API: food/<barcode>, meals GET/POST, meals/<id>/items
- [x] test/test_meal.py (8 passing); browser + curl flow verified on dev
- [ ] Set `OFF_USER` / `OFF_PASSWORD` in .env (dev writes go to staging world.openfoodfacts.net) and try one real contribution
- [x] Run migration on prod (confirmed by jason 2026-11-21; migration files removed)

- [x] Edit item amount (scales snapshot), edit own custom foods (`/meal/food/mine`) — 2026-09-30
- [x] API: all GETs now check the key's read bit (`_require_read`); test/test_api_perms.py

### Skipped for now
- Daily macro targets, charts, volume→grams density table
