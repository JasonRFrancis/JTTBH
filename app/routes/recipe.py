import io
import os
import time
import uuid

import requests
from flask import (
    Blueprint, abort, current_app, flash, jsonify, redirect,
    render_template, request, send_file, session, url_for,
)

from app.models.meal_model import FoodModel, recipe_nutrition
from app.models.recipe_model import RecipeModel
from app.services.off_client import to_grams
from app.services.recipe_extract import (
    REASONS, describe_fetch_error, extract_and_save, fetch_recipe, fill_missing, is_link_only,
    clip_page, parse_recipe_text, save_extracted,
)
from app.services.decorators import (
    PERM_RECIPE,
    login_required,
    permission_required_read,
    permission_required_write,
)

recipe_bp = Blueprint('recipe', __name__)

ALLOWED_EXTENSIONS = {'jpg', 'jpeg', 'png', 'webp', 'gif'}
_STOP_WORDS = frozenset({'a', 'an', 'the'})
# gunicorn kills a request after 30 s. One recipe can take three fetches (the
# page, then archive.org's lookup and copy), so each fetch gets a short timeout
# and a batch stops starting new recipes after 12 s.
_PAGE_TIMEOUT = 7
_BATCH_PAGE_TIMEOUT = 5
_BATCH_SIZE = 10
_BATCH_SECONDS = 12


def _recipe_bookmarklet(username: str) -> str:
    """Save Recipe bookmarklet: opens the clip popup and hands it the page's HTML."""
    origin = request.host_url.rstrip('/')
    return (
        "javascript:(function(){{"
        "var o='{origin}';"
        "var w=window.open(o+'/{username}/recipe/clip?url='+encodeURIComponent(location.href)"
        "+'&title='+encodeURIComponent(document.title),'jttbh_recipe','width=520,height=440');"
        "var x=document.documentElement.outerHTML.slice(0,3000000);"
        "window.addEventListener('message',function(e){{"
        "if(e.source===w&&e.origin===o&&e.data==='jttbh-recipe-ready')"
        "w.postMessage({{jttbh:'recipe',html:x}},o);}});"
        "}})();"
    ).format(origin=origin, username=username)


def _sort_key(title: str) -> str:
    words = (title or '').strip().split()
    if words and words[0].lower() in _STOP_WORDS:
        words = words[1:]
    return ' '.join(words).lower()


# ---------------------------------------------------------------------------
# GET routes
# ---------------------------------------------------------------------------

@recipe_bp.route('/index')
@login_required
@permission_required_read(PERM_RECIPE)
def index(username: str):
    recipes = RecipeModel.get_recipes(session['user_id'])
    groups: dict[str, list] = {}
    for r in recipes:
        key = (r['type'] or '').strip() or 'Other'
        groups.setdefault(key, []).append(r)
    sorted_groups = []
    for type_name in sorted(groups.keys(), key=lambda x: (x == 'Other', x.lower())):
        group = groups[type_name]
        favorites = sorted([r for r in group if r.get('favorite')], key=lambda r: _sort_key(r['title']))
        rest = sorted([r for r in group if not r.get('favorite')], key=lambda r: _sort_key(r['title']))
        sorted_groups.append((type_name, favorites, rest))
    return render_template('recipe_index.html', username=username, area='recipe', groups=sorted_groups,
                           link_only_count=sum(1 for r in recipes if is_link_only(r)),
                           manual=RecipeModel.get_extract_failures(session['user_id']), reasons=REASONS)


@recipe_bp.route('/archive')
@login_required
@permission_required_read(PERM_RECIPE)
def archive_view(username: str):
    recipes = RecipeModel.get_archived_recipes(session['user_id'])
    return render_template('recipe_archive.html', username=username, area='recipe', recipes=recipes)


@recipe_bp.route('/search')
@login_required
@permission_required_read(PERM_RECIPE)
def search(username: str):
    q = request.args.get('q', '').strip()
    results = RecipeModel.search_recipes(session['user_id'], q) if q else []
    return render_template('recipe_search.html', username=username, area='recipe', q=q, results=results)


@recipe_bp.route('/suggest')
@login_required
@permission_required_read(PERM_RECIPE)
def suggest(username: str):
    """Autocomplete for the search box: title matches first, then ingredient/notes matches."""
    q = request.args.get('q', '').strip()
    if len(q) < 2:
        return jsonify([])
    results = RecipeModel.search_recipes(session['user_id'], q)
    results.sort(key=lambda r: (q.lower() not in (r['title'] or '').lower(), _sort_key(r['title'])))
    return jsonify([
        {
            'title': r['title'],
            'type': r['type'] or '',
            'url': url_for('recipe.detail', username=username, recipe_id=r['recipeID']),
        }
        for r in results[:8]
    ])


@recipe_bp.route('/detail/<recipe_id>')
@login_required
@permission_required_read(PERM_RECIPE)
def detail(username: str, recipe_id: str):
    recipe = RecipeModel.get_recipe(recipe_id, session['user_id'])
    if not recipe:
        abort(404)
    images = RecipeModel.get_images(recipe_id, session['user_id'])
    foods = FoodModel.get_many(i.get('foodID') for i in recipe['ingredients_list'])
    n = recipe_nutrition(recipe, foods) if foods else None
    return render_template('recipe_detail.html', username=username, area='recipe', recipe=recipe, images=images, n=n,
                           link_only=is_link_only(recipe),
                           manual=RecipeModel.get_extract_failures(session['user_id']).get(recipe_id), reasons=REASONS)


@recipe_bp.route('/add')
@login_required
@permission_required_read(PERM_RECIPE)
def add(username: str):
    return render_template('recipe_form.html', username=username, area='recipe', recipe=None, images=[],
                           types=RecipeModel.get_types(session['user_id']))


@recipe_bp.route('/edit/<recipe_id>')
@login_required
@permission_required_read(PERM_RECIPE)
def edit(username: str, recipe_id: str):
    recipe = RecipeModel.get_recipe(recipe_id, session['user_id'])
    if not recipe:
        abort(404)
    images = RecipeModel.get_images(recipe_id, session['user_id'])
    return render_template('recipe_form.html', username=username, area='recipe', recipe=recipe, images=images,
                           types=RecipeModel.get_types(session['user_id']))


# ---------------------------------------------------------------------------
# POST — extract
# ---------------------------------------------------------------------------

@recipe_bp.route('/extract/post', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
def extract(username: str):
    data = request.get_json(silent=True) or {}
    url = (data.get('url') or '').strip()
    if not url:
        return jsonify({'status': 'error', 'message': 'No URL provided.'})
    try:
        result = fetch_recipe(url)
        return jsonify({'status': 'ok', 'data': result})
    except Exception as e:  # noqa: BLE001
        return jsonify({'status': 'error', 'message': str(e)})


# ---------------------------------------------------------------------------
# POST — CRUD
# ---------------------------------------------------------------------------

@recipe_bp.route('/create/post', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def create(username: str):
    data = _form_to_recipe_data()
    link = data['source'] if data['source'].startswith(('http://', 'https://')) else ''
    if not data.get('title') and link:
        data['title'] = link  # replaced by the page's title when extraction works
    if not data.get('title'):
        flash('Add a title or a recipe link.', 'error')
        return redirect(url_for('recipe.add', username=username))
    recipe_id = RecipeModel.create_recipe(session['user_id'], data)
    if link and (not data['ingredients'] or not data['directions']):
        # Saved with just a link: read the recipe from the page now
        status, message = extract_and_save(recipe_id, session['user_id'], timeout=_PAGE_TIMEOUT)
        if status == 'filled':
            flash(f'Recipe saved and filled in from the link ({message}).', 'success')
        elif status == 'partial':
            flash(f'Recipe saved. {message}', 'warning')
        else:
            flash(f"Recipe saved, but it couldn't be read from the link: {message}", 'warning')
    else:
        flash('Recipe created.', 'success')
    return redirect(url_for('recipe.detail', username=username, recipe_id=recipe_id))


@recipe_bp.route('/update/post/<recipe_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def update(username: str, recipe_id: str):
    recipe = RecipeModel.get_recipe(recipe_id, session['user_id'])
    if not recipe:
        abort(404)
    data = _form_to_recipe_data()
    if not data.get('title'):
        flash('Title is required.', 'error')
        return redirect(url_for('recipe.edit', username=username, recipe_id=recipe_id))
    data['favorite'] = recipe.get('favorite', 0)
    data['want_to_try'] = recipe.get('want_to_try', 0)
    data['archived'] = recipe.get('archived', 0)
    RecipeModel.update_recipe(recipe_id, session['user_id'], data)
    flash('Recipe updated.', 'success')
    return redirect(url_for('recipe.detail', username=username, recipe_id=recipe_id))


@recipe_bp.route('/delete/post/<recipe_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def delete(username: str, recipe_id: str):
    recipe = RecipeModel.get_recipe(recipe_id, session['user_id'])
    if not recipe:
        abort(404)
    RecipeModel.delete_recipe(recipe_id, session['user_id'])
    flash('Recipe deleted.', 'success')
    return redirect(url_for('recipe.index', username=username))


@recipe_bp.route('/favorite/toggle/post/<recipe_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def favorite_toggle(username: str, recipe_id: str):
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    new_val = RecipeModel.toggle_favorite(recipe_id, session['user_id'])
    if new_val is None:
        if is_ajax:
            return jsonify({'status': 'error', 'message': 'Recipe not found.'})
        flash('Recipe not found.', 'error')
        return redirect(url_for('recipe.index', username=username))
    if is_ajax:
        return jsonify({'status': 'ok', 'favorite': new_val})
    return redirect(request.referrer or url_for('recipe.detail', username=username, recipe_id=recipe_id))


@recipe_bp.route('/want_to_try/toggle/post/<recipe_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def want_to_try_toggle(username: str, recipe_id: str):
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    new_val = RecipeModel.toggle_want_to_try(recipe_id, session['user_id'])
    if new_val is None:
        if is_ajax:
            return jsonify({'status': 'error', 'message': 'Recipe not found.'})
        flash('Recipe not found.', 'error')
        return redirect(url_for('recipe.index', username=username))
    if is_ajax:
        return jsonify({'status': 'ok', 'want_to_try': new_val})
    return redirect(request.referrer or url_for('recipe.detail', username=username, recipe_id=recipe_id))


@recipe_bp.route('/archive/toggle/post/<recipe_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def archive_toggle(username: str, recipe_id: str):
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    new_val = RecipeModel.toggle_archive(recipe_id, session['user_id'])
    if new_val is None:
        if is_ajax:
            return jsonify({'status': 'error', 'message': 'Recipe not found.'})
        flash('Recipe not found.', 'error')
        return redirect(url_for('recipe.index', username=username))
    if is_ajax:
        return jsonify({'status': 'ok', 'archived': new_val})
    return redirect(request.referrer or url_for('recipe.detail', username=username, recipe_id=recipe_id))


# ---------------------------------------------------------------------------
# Nutrition — link ingredients to Open Food Facts foods
# ---------------------------------------------------------------------------

@recipe_bp.route('/nutrition/<recipe_id>')
@login_required
@permission_required_read(PERM_RECIPE)
def nutrition(username: str, recipe_id: str):
    recipe = RecipeModel.get_recipe(recipe_id, session['user_id'])
    if not recipe:
        abort(404)
    foods = FoodModel.get_many(i.get('foodID') for i in recipe['ingredients_list'])
    return render_template('recipe_nutrition.html', username=username, area='recipe', recipe=recipe,
                           foods=foods, n=recipe_nutrition(recipe, foods))


@recipe_bp.route('/link/<recipe_id>/<int:idx>')
@login_required
@permission_required_read(PERM_RECIPE)
def link(username: str, recipe_id: str, idx: int):
    recipe = RecipeModel.get_recipe(recipe_id, session['user_id'])
    if not recipe or idx >= len(recipe['ingredients_list']):
        abort(404)
    ing = recipe['ingredients_list'][idx]
    q = request.args.get('q', ing.get('item', '')).strip()
    results, off_error = FoodModel.search(session['user_id'], q) if q else ([], None)
    return render_template('recipe_link.html', username=username, area='recipe', recipe=recipe,
                           idx=idx, ing=ing, q=q, results=results, off_error=off_error)


@recipe_bp.route('/link/post/<recipe_id>/<int:idx>', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def link_post(username: str, recipe_id: str, idx: int):
    recipe = RecipeModel.get_recipe(recipe_id, session['user_id'])
    if not recipe or idx >= len(recipe['ingredients_list']):
        abort(404)
    food = FoodModel.get(request.form.get('foodID', ''))
    if not food:
        flash('Food not found.', 'error')
        return redirect(url_for('recipe.nutrition', username=username, recipe_id=recipe_id))
    ing = recipe['ingredients_list'][idx]
    ing['foodID'] = food['foodID']
    ing['grams'] = _auto_grams(ing, food) or ing.get('grams')
    _save_ingredients(recipe)
    if not ing['grams']:
        flash(f"Linked {ing['item']} → {food['name']}. Enter its grams below.", 'warning')
    else:
        flash(f"Linked {ing['item']} → {food['name']} ({ing['grams']} g).", 'success')
    return redirect(url_for('recipe.nutrition', username=username, recipe_id=recipe_id))


@recipe_bp.route('/review')
@login_required
@permission_required_read(PERM_RECIPE)
def review(username: str):
    """Recipes saved as just a link: waiting to be extracted, and ones whose page couldn't be read."""
    rows = RecipeModel.get_unextracted(session['user_id'])
    waiting = [r for r in rows if not r['extract_reason']]
    by_reason = {reason: [r for r in rows if r['extract_reason'] == reason] for reason in REASONS}
    return render_template('recipe_review.html', username=username, area='recipe',
                           waiting=waiting, by_reason=by_reason, reasons=REASONS, batch_size=_BATCH_SIZE,
                           bookmarklet=_recipe_bookmarklet(username))


@recipe_bp.route('/review/<recipe_id>')
@login_required
@permission_required_read(PERM_RECIPE)
def review_item(username: str, recipe_id: str):
    """Preview what extraction would add. Reads the page; saves nothing."""
    recipe = RecipeModel.get_recipe(recipe_id, session['user_id'])
    if not recipe:
        abort(404)
    changes, error, extracted = {}, None, {}
    try:
        extracted = fetch_recipe(recipe['source'], timeout=_PAGE_TIMEOUT)
        changes = fill_missing(recipe, extracted)
    except Exception as e:  # noqa: BLE001
        error = describe_fetch_error(e)
    if not error and not changes.get('ingredients') and not changes.get('directions'):
        error = 'No recipe found on the page.'
    return render_template('recipe_review_item.html', username=username, area='recipe',
                           recipe=recipe, changes=changes, error=error,
                           from_archive=extracted.get('from_archive'))


@recipe_bp.route('/extract/post/<recipe_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def extract_one(username: str, recipe_id: str):
    if not RecipeModel.get_recipe(recipe_id, session['user_id']):
        abort(404)
    status, message = extract_and_save(recipe_id, session['user_id'], timeout=_PAGE_TIMEOUT)
    if status == 'filled':
        flash(f'Filled in from the link ({message}).', 'success')
        return redirect(url_for('recipe.detail', username=username, recipe_id=recipe_id))
    if status == 'partial':
        flash(message, 'warning')
        return redirect(url_for('recipe.detail', username=username, recipe_id=recipe_id))
    flash(f"Couldn't read the recipe from the link: {message}", 'warning')
    return redirect(url_for('recipe.review', username=username))


@recipe_bp.route('/extract/paste/post/<recipe_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def extract_paste(username: str, recipe_id: str):
    """For sites that block the server: the person copies the recipe from their browser and pastes it here."""
    recipe = RecipeModel.get_recipe(recipe_id, session['user_id'])
    if not recipe:
        abort(404)
    extracted = parse_recipe_text(request.form.get('text', ''), lenient=True)
    status, message = save_extracted(recipe, session['user_id'], extracted, source_label='pasted text')
    if status == 'not_recipe':
        flash("Couldn't find ingredients or steps in the pasted text. Put each ingredient and each step on its own line.", 'warning')
        return redirect(url_for('recipe.review_item', username=username, recipe_id=recipe_id))
    flash(f'Filled in from the pasted text ({message}).' if status == 'filled' else message,
          'success' if status == 'filled' else 'warning')
    return redirect(url_for('recipe.detail', username=username, recipe_id=recipe_id))


@recipe_bp.route('/clip')
@login_required
@permission_required_read(PERM_RECIPE)
def clip(username: str):
    """Popup the Save Recipe bookmarklet opens; it receives the page's HTML from the opener."""
    return render_template('recipe_clip.html', username=username,
                           url=request.args.get('url', ''), title=request.args.get('title', ''))


_CLIP_HTML_MAX = 3_000_000  # characters; recipe pages are usually 200 KB to 1 MB


@recipe_bp.route('/clip/post', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def clip_post(username: str):
    """
    Save the recipe from the bookmarklet. Called by fetch() from the popup, so
    it answers JSON (like bookmark content_post). Takes a JSON body so the
    page's HTML isn't copied into the request log, which records form fields.
    """
    data = request.get_json(silent=True) or {}
    url = (data.get('url') or '').strip()
    if not url.startswith(('http://', 'https://')):
        return jsonify({'status': 'error', 'message': 'This only works on a web page.'}), 400
    html = (data.get('html') or '')[:_CLIP_HTML_MAX] or None
    status, message, recipe_id = clip_page(session['user_id'], url, data.get('title') or '', html)
    return jsonify({
        'status': status,
        'message': message,
        'url': url_for('recipe.detail', username=username, recipe_id=recipe_id),
    })


@recipe_bp.route('/extract/batch/post', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def extract_batch(username: str):
    """Extract the next few waiting recipes, stopping early to stay inside the server's request timeout."""
    waiting = [r for r in RecipeModel.get_unextracted(session['user_id']) if not r['extract_reason']]
    started = time.monotonic()
    done = filled = 0
    for r in waiting[:_BATCH_SIZE]:
        if time.monotonic() - started > _BATCH_SECONDS:
            break
        status, _ = extract_and_save(r['recipeID'], session['user_id'], timeout=_BATCH_PAGE_TIMEOUT)
        done += 1
        filled += status == 'filled'
    if not done:
        flash('Nothing waiting to extract.', 'message')
    else:
        missed = done - filled
        flash(f"Filled in {filled} of {done} recipes."
              + (f" {missed} need a look and moved to the lists below." if missed else ''),
              'success' if filled else 'warning')
    return redirect(url_for('recipe.review', username=username))


@recipe_bp.route('/review/archive/post', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def review_archive(username: str):
    ids = request.form.getlist('recipe_id')
    n = RecipeModel.set_archived(ids, session['user_id'])
    flash(f"Archived {n} recipe{'s' if n != 1 else ''}. They're under View archived recipes.", 'success' if n else 'message')
    return redirect(url_for('recipe.review', username=username))


@recipe_bp.route('/review/retry/post', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def review_retry(username: str):
    """Move the selected recipes back to Waiting, so the next batch tries them again."""
    ids = request.form.getlist('recipe_id')
    for recipe_id in ids:
        RecipeModel.clear_extract_failure(recipe_id, session['user_id'])
    flash(f"Moved {len(ids)} back to the waiting list.", 'success' if ids else 'message')
    return redirect(url_for('recipe.review', username=username))


@recipe_bp.route('/review/delete/post', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def review_delete(username: str):
    n = 0
    for recipe_id in request.form.getlist('recipe_id'):
        if RecipeModel.get_recipe(recipe_id, session['user_id']):
            RecipeModel.delete_recipe(recipe_id, session['user_id'])
            RecipeModel.clear_extract_failure(recipe_id, session['user_id'])
            n += 1
    flash(f"Deleted {n} recipe{'s' if n != 1 else ''}.", 'success' if n else 'message')
    return redirect(url_for('recipe.review', username=username))


@recipe_bp.route('/nutrition/update/post/<recipe_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def nutrition_update(username: str, recipe_id: str):
    recipe = RecipeModel.get_recipe(recipe_id, session['user_id'])
    if not recipe:
        abort(404)
    unlink = set(request.form.getlist('unlink'))
    for idx, ing in enumerate(recipe['ingredients_list']):
        if str(idx) in unlink:
            ing.pop('foodID', None)
            ing.pop('grams', None)
        elif f'grams_{idx}' in request.form:
            ing['grams'] = _float_or_none(request.form[f'grams_{idx}'])
    _save_ingredients(recipe)
    flash('Nutrition links saved.', 'success')
    return redirect(url_for('recipe.nutrition', username=username, recipe_id=recipe_id))


# ---------------------------------------------------------------------------
# POST — images
# ---------------------------------------------------------------------------

@recipe_bp.route('/image/add/post/<recipe_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def image_add(username: str, recipe_id: str):
    recipe = RecipeModel.get_recipe(recipe_id, session['user_id'])
    if not recipe:
        return jsonify({'status': 'error', 'message': 'Recipe not found.'})

    caption = request.form.get('caption', '').strip()
    file = request.files.get('image_file')
    url = request.form.get('image_url', '').strip()

    if file and file.filename:
        ext = file.filename.rsplit('.', 1)[-1].lower()
        if ext not in ALLOWED_EXTENSIONS:
            return jsonify({'status': 'error', 'message': 'File type not allowed.'})
        filename = f"{uuid.uuid4()}.{ext}"
        upload_dir = current_app.config.get('UPLOAD_FOLDER', '')
        if not upload_dir:
            return jsonify({'status': 'error', 'message': 'Upload folder not configured.'})
        os.makedirs(upload_dir, exist_ok=True)
        file.save(os.path.join(upload_dir, filename))
        url = f"/static/uploads/recipes/{filename}"
    elif not url:
        return jsonify({'status': 'error', 'message': 'No image provided.'})

    image_id = RecipeModel.add_image(recipe_id, session['user_id'], url, caption)
    return jsonify({'status': 'ok', 'imageID': image_id, 'url': url, 'caption': caption})


@recipe_bp.route('/image/delete/post/<image_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
@permission_required_write(PERM_RECIPE)
def image_delete(username: str, image_id: str):
    row = RecipeModel.delete_image(image_id, session['user_id'])
    if not row:
        return jsonify({'status': 'error', 'message': 'Image not found.'})
    # Delete local file if it was uploaded
    img_url = row.get('url', '')
    if img_url.startswith('/static/uploads/recipes/'):
        filename = img_url.rsplit('/', 1)[-1]
        upload_dir = current_app.config.get('UPLOAD_FOLDER', '')
        if upload_dir:
            filepath = os.path.join(upload_dir, filename)
            if os.path.exists(filepath):
                os.remove(filepath)
    return jsonify({'status': 'ok'})


# ---------------------------------------------------------------------------
# POST — PDF export
# ---------------------------------------------------------------------------

@recipe_bp.route('/pdf/post', methods=['POST'])
@login_required
@permission_required_read(PERM_RECIPE)
def pdf(username: str):
    recipe_ids = request.form.getlist('recipe_id')
    if not recipe_ids:
        flash('Select at least one recipe.', 'error')
        return redirect(url_for('recipe.index', username=username))

    user_id = session['user_id']
    recipes = []
    for rid in recipe_ids:
        r = RecipeModel.get_recipe(rid, user_id)
        if r:
            r['images'] = RecipeModel.get_images(rid, user_id)
            recipes.append(r)

    if not recipes:
        flash('No valid recipes selected.', 'error')
        return redirect(url_for('recipe.index', username=username))

    html = render_template('recipe_pdf.html', recipes=recipes)

    try:
        import weasyprint
        pdf_bytes = weasyprint.HTML(string=html, base_url=request.url_root).write_pdf()
    except Exception as e:  # noqa: BLE001
        flash(f'PDF generation failed: {e}', 'error')
        return redirect(url_for('recipe.index', username=username))

    return send_file(
        io.BytesIO(pdf_bytes),
        mimetype='application/pdf',
        as_attachment=True,
        download_name='recipes.pdf',
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _form_to_recipe_data() -> dict:
    from app.services.recipe_utils import parse_amount_input, standardize_unit  # noqa: PLC0415
    amounts = request.form.getlist('ingredient_amount[]')
    units = request.form.getlist('ingredient_unit[]')
    items = request.form.getlist('ingredient_item[]')
    notes_list = request.form.getlist('ingredient_note[]')
    is_subtitles = request.form.getlist('ingredient_is_subtitle[]')
    food_ids = request.form.getlist('ingredient_food[]')
    grams_list = request.form.getlist('ingredient_grams[]')
    # Pad optional lists to match items length for forms that predate these fields
    for lst in (is_subtitles, food_ids, grams_list):
        lst.extend([''] * (len(items) - len(lst)))
    ingredients = []
    for a, u, i, n, sub, food_id, grams in zip(amounts, units, items, notes_list, is_subtitles, food_ids, grams_list):
        if sub:
            if i.strip():
                ingredients.append({'subtitle': i.strip()})
        elif i.strip():
            ing = {
                'amount': parse_amount_input(a),
                'unit': standardize_unit(u.strip()),
                'item': i.strip(),
                'note': n.strip(),
            }
            if food_id:
                # Weight amounts re-derive grams so editing "1 lb" → "2 lb" stays correct
                ing['foodID'] = food_id
                ing['grams'] = to_grams(ing['amount'], ing['unit']) or _float_or_none(grams)
            ingredients.append(ing)
    directions = [d.strip() for d in request.form.getlist('direction[]') if d.strip()]
    return {
        'title': request.form.get('title', '').strip(),
        'source': request.form.get('source', '').strip(),
        'type': request.form.get('type', '').strip(),
        'servings': request.form.get('servings', '').strip(),
        'prep_time': request.form.get('prep_time', '').strip(),
        'cook_time': request.form.get('cook_time', '').strip(),
        'ingredients': ingredients,
        'directions': directions,
        'notes': request.form.get('notes', '').strip(),
    }


def _auto_grams(ing: dict, food: dict) -> float | None:
    if ing.get('amount'):
        return to_grams(ing['amount'], ing.get('unit'), food.get('serving_g'))
    # Imported recipes often keep "1 1/2 lbs flank steak" all in `item`; trust the parse for weights only
    from app.services.recipe_utils import parse_amount_input, parse_ingredient_text  # noqa: PLC0415
    p = parse_ingredient_text(ing.get('item', ''))
    return to_grams(parse_amount_input(p.get('amount', '')), p.get('unit'))


def _save_ingredients(recipe: dict) -> None:
    data = dict(recipe, ingredients=recipe['ingredients_list'], directions=recipe['directions_list'])
    RecipeModel.update_recipe(recipe['recipeID'], session['user_id'], data)


def _float_or_none(v) -> float | None:
    try:
        return float(v) if float(v) > 0 else None
    except (TypeError, ValueError):
        return None
