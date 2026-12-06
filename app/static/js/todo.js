/**
 * todo.js
 * =======
 * Progressive-enhancement JavaScript for the Todo feature.
 *
 * All functionality degrades gracefully: the page works without JS using
 * plain HTML forms and standard HTTP navigation.
 *
 * Sections
 * --------
 * 1.  Constants & helpers
 * 2.  AJAX form submission with fallback
 * 4.  Inline title editing (click-to-edit, blur/enter to save)
 * 5.  Auto-submit new-todo form on Enter / blur with content
 * 6.  Auto-grow: add a blank slot when the last input is filled
 * 7.  Drag-and-drop reordering within a list
 * 8.  Date navigation: date-picker form auto-submit
 * 9.  Detail panel: close when clicking outside
 * 10. Initialisation
 */

/* =========================================================================
   1. Constants & helpers
   ========================================================================= */

const USERNAME = (() => {
  // Extract from the current path: /<username>/todo/...
  const parts = window.location.pathname.split('/');
  return parts[1] || '';
})();

/**
 * Build a route URL for the todo blueprint.
 *
 * @param {string} action  e.g. 'toggle/post', 'create/post'
 * @param {string} [id]    Optional resource ID segment.
 * @returns {string}
 */
function todoUrl(action, id) {
  const base = `/${USERNAME}/todo/${action}`;
  return id ? `${base}/${id}` : base;
}

/**
 * Shallow-debounce: return a function that delays invocation.
 *
 * @param {Function} fn
 * @param {number}   ms
 * @returns {Function}
 */
function debounce(fn, ms) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}


/* =========================================================================
   2. AJAX form submission with fallback
   ========================================================================= */

/**
 * Submit a form via fetch with XMLHttpRequest header so Flask can detect
 * AJAX.  Falls back to native form.submit() on network error.
 *
 * @param {HTMLFormElement} form
 * @param {Function}        [onSuccess]  Called when server responds 2xx.
 * @param {Function}        [onError]    Called on non-redirect error.
 */
function submitForm(form, onSuccess, onError, formData) {
  formData = formData || new FormData(form);

  fetch(form.action, {
    method: form.method || 'POST',
    body: formData,
    headers: { 'X-Requested-With': 'XMLHttpRequest' },
    redirect: 'follow',
  })
    .then((r) => {
      // The routes answer a POST with a redirect (PRG); fetch follows it, so a
      // redirected 200 is a success too. Stay on the page either way.
      if (r.ok) {
        onSuccess && onSuccess(r);
      } else {
        onError ? onError(r) : form.submit();
      }
    })
    .catch(() => {
      // Network failure — degrade to synchronous submit
      form.submit();
    });
}


/**
 * Re-render one list from the server without reloading the page: fetch the
 * current URL, take the matching <todo-list>, swap its contents in and wire
 * the new elements. The list element itself stays, so its drag-and-drop
 * listeners keep working.
 *
 * @param {HTMLElement} listEl
 * @returns {Promise<void>}
 */
function refreshList(listEl) {
  const idx = [...document.querySelectorAll('todo-list')].indexOf(listEl);
  return fetch(window.location.href, { cache: 'no-store', headers: { 'X-Requested-With': 'XMLHttpRequest' } })
    .then((r) => (r.ok ? r.text() : Promise.reject(r)))
    .then((html) => {
      const doc = new DOMParser().parseFromString(html, 'text/html');
      const fresh = doc.querySelectorAll('todo-list')[idx];
      if (!fresh) { window.location.reload(); return; }
      listEl.innerHTML = fresh.innerHTML;
      wireItems(listEl);
    })
    .catch(() => window.location.reload());
}

/**
 * Attach per-element behaviour inside *scope* (idempotent).
 *
 * @param {ParentNode} scope
 */
function wireItems(scope) {
  initInlineEditing(scope);
  initNewTodoForms(scope);
  scope.querySelectorAll('.todo-item__toggle-btn').forEach((btn) => { btn.hidden = true; });
  if (scope.matches && scope.matches('todo-list')) observeLastSlot(scope);
}


/* =========================================================================
   4. Inline title editing
   ========================================================================= */

/**
 * Enable click-to-edit on all todo item titles.
 * On blur or Enter, submit the hidden update form via AJAX.
 */
function initInlineEditing(scope) {
  (scope || document).querySelectorAll('.todo-item__title').forEach((titleEl) => {
    if (titleEl.dataset.wired) return;
    titleEl.dataset.wired = '1';
    const item = titleEl.closest('todo-item');
    if (!item) return;
    const updateForm = item.querySelector('.todo-item__form');
    if (!updateForm) return;

    titleEl.addEventListener('dblclick', () => {
      if (titleEl.contentEditable === 'true') return; // already editing
      // Edit the Markdown source, not the rendered text, so formatting survives.
      titleEl.textContent = titleEl.dataset.raw || titleEl.textContent;
      titleEl.contentEditable = 'true';
      titleEl.focus();

      // Place cursor at end
      const range = document.createRange();
      range.selectNodeContents(titleEl);
      range.collapse(false);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
    });

    const saveTitle = debounce(() => {
      const newTitle = titleEl.textContent.trim();
      if (!newTitle) {
        // Restore original if emptied
        titleEl.textContent = titleEl.dataset.raw || titleEl.textContent;
        titleEl.contentEditable = 'false';
        return;
      }
      titleEl.contentEditable = 'false';
      titleEl.dataset.raw = newTitle;

      const titleInput = updateForm.querySelector('input[name="title"]');
      if (titleInput) titleInput.value = newTitle;

      submitForm(updateForm, () => {
        // Markdown is rendered by the server; show the source until next load.
        titleEl.textContent = newTitle;
      });
    }, 300);

    titleEl.addEventListener('blur', saveTitle);

    titleEl.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        titleEl.blur();
      }
      if (e.key === 'Escape') {
        titleEl.textContent = titleEl.dataset.raw || '';
        titleEl.contentEditable = 'false';
      }
    });
  });
}


/* =========================================================================
   5. Auto-submit new-todo form on Enter / blur with content
   ========================================================================= */

/**
 * Wire up all .todo-new forms:
 * - Pressing Enter submits immediately via AJAX then adds a new blank slot.
 * - Blurring with non-empty text also submits.
 *
 * @param {HTMLElement} [scope]  Scope to search within (defaults to document).
 */
function initNewTodoForms(scope) {
  const root = scope || document;
  root.querySelectorAll('.todo-new').forEach((form) => {
    if (form.dataset.wired) return;
    form.dataset.wired = '1';

    const input = form.querySelector('input[name="title"]');
    if (!input) return;

    const handleSubmit = (keepTyping) => {
      const title = input.value.trim();
      if (!title) return;

      const listEl = form.closest('todo-list');

      // Read the form before clearing it, so a blur during the request can't
      // submit the same title twice.
      const data = new FormData(form);
      input.value = '';
      submitForm(form, () => {
        if (!listEl) return;
        refreshList(listEl).then(() => {
          // Enter: keep typing in this list's next blank slot
          if (!keepTyping) return;
          const next = listEl.querySelector('todo-item.todo-item--blank input[name="title"]');
          if (next) next.focus();
        });
      }, null, data);
    };

    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        handleSubmit(true);
      }
    });

    input.addEventListener('blur', () => {
      if (input.value.trim()) handleSubmit(false);
    });
  });
}


/**
 * After an Enter-triggered reload, focus the first blank slot of the list the
 * user was typing in.
 */
function restoreNewTodoFocus() {
  let idx = null;
  try {
    idx = sessionStorage.getItem('todoRefocusList');
    sessionStorage.removeItem('todoRefocusList');
  } catch (_) { return; }
  if (idx === null) return;
  const listEl = document.querySelectorAll('todo-list')[Number(idx)];
  const input = listEl && listEl.querySelector('todo-item.todo-item--blank input[name="title"]');
  if (input) input.focus();
}


/* =========================================================================
   6. Auto-grow: add blank slot when last input is filled
   ========================================================================= */

/**
 * For each todo-list, watch the last blank input.  When it receives a
 * non-empty value, append a fresh blank slot so the list always has room.
 */
function initAutoGrow() {
  document.querySelectorAll('todo-list').forEach((listEl) => {
    observeLastSlot(listEl);
  });
}

function observeLastSlot(listEl) {
  const blanks = listEl.querySelectorAll('todo-item.todo-item--blank');
  if (!blanks.length) return;

  const lastBlank = blanks[blanks.length - 1];
  const input = lastBlank.querySelector('input[name="title"]');
  if (!input || input.dataset.growWired) return;
  input.dataset.growWired = '1';

  const onInput = () => {
    if (input.value.trim()) {
      input.removeEventListener('input', onInput);
      addBlankSlot(listEl, lastBlank);
    }
  };
  input.addEventListener('input', onInput);
}

/**
 * Clone the last blank slot's form structure and append a new empty one.
 *
 * @param {Element} listEl      The todo-list element.
 * @param {Element} lastBlank   The current last blank todo-item.
 */
function addBlankSlot(listEl, lastBlank) {
  const newSlot = document.createElement('todo-item');
  newSlot.className = 'todo-item--blank';
  newSlot.setAttribute('role', 'listitem');

  const sourceForm = lastBlank.querySelector('form.todo-new');
  if (!sourceForm) return;

  const newForm = document.createElement('form');
  newForm.className = 'todo-new';
  newForm.method = 'post';
  newForm.action = sourceForm.action;

  // Copy hidden inputs
  sourceForm.querySelectorAll('input[type="hidden"]').forEach((hidden) => {
    const copy = document.createElement('input');
    copy.type = 'hidden';
    copy.name = hidden.name;
    copy.value = hidden.value;
    newForm.appendChild(copy);
  });

  const textInput = document.createElement('input');
  textInput.type = 'text';
  textInput.name = 'title';
  textInput.placeholder = 'Add item…';
  textInput.autocomplete = 'off';
  newForm.appendChild(textInput);

  newSlot.appendChild(newForm);
  listEl.appendChild(newSlot);

  // Wire up the new form and observe it for further growth
  initNewTodoForms(newSlot);
  observeLastSlot(listEl);
}


/* =========================================================================
   7. Drag-and-drop reordering (within-list) + cross-list move
   ========================================================================= */

let _globalDragging = null;
let _dragSourceList = null;

/**
 * Enable HTML5 drag-and-drop reordering within each todo-list,
 * and cross-list moves between lists.
 */
function initDragDrop() {
  document.querySelectorAll('todo-list').forEach((listEl) => {
    initListDragDrop(listEl);
  });
}

function initListDragDrop(listEl) {
  listEl.addEventListener('dragstart', (e) => {
    const item = e.target.closest('todo-item[data-id]');
    if (!item) return;
    _globalDragging = item;
    _dragSourceList = listEl;
    item.classList.add('todo-item--dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', item.dataset.id);
  });

  listEl.addEventListener('dragend', () => {
    if (_globalDragging) {
      _globalDragging.classList.remove('todo-item--dragging');
      _globalDragging = null;
      _dragSourceList = null;
    }
    document.querySelectorAll('.todo-item--drag-over').forEach((el) => {
      el.classList.remove('todo-item--drag-over');
    });
    document.querySelectorAll('todo-list.todo-list--drag-target').forEach((el) => {
      el.classList.remove('todo-list--drag-target');
    });
  });

  listEl.addEventListener('dragover', (e) => {
    if (!_globalDragging) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    const target = e.target.closest('todo-item[data-id]');
    document.querySelectorAll('.todo-item--drag-over').forEach((el) => {
      el.classList.remove('todo-item--drag-over');
    });
    document.querySelectorAll('todo-list.todo-list--drag-target').forEach((el) => {
      el.classList.remove('todo-list--drag-target');
    });
    if (target && target !== _globalDragging) {
      target.classList.add('todo-item--drag-over');
    } else if (!target) {
      listEl.classList.add('todo-list--drag-target');
    }
  });

  listEl.addEventListener('drop', (e) => {
    e.preventDefault();
    document.querySelectorAll('.todo-item--drag-over, todo-list.todo-list--drag-target').forEach((el) => {
      el.classList.remove('todo-item--drag-over');
      el.classList.remove('todo-list--drag-target');
    });
    if (!_globalDragging) return;

    const target = e.target.closest('todo-item[data-id]');
    const isSameList = listEl === _dragSourceList;

    if (isSameList) {
      // Within-list reorder
      if (!target || _globalDragging === target) return;
      const allItems = [...listEl.querySelectorAll('todo-item[data-id]')];
      const fromIdx = allItems.indexOf(_globalDragging);
      const toIdx   = allItems.indexOf(target);
      if (fromIdx < toIdx) target.after(_globalDragging);
      else target.before(_globalDragging);

      const updatedItems = [...listEl.querySelectorAll('todo-item[data-id]')];
      const payload = {
        todos: updatedItems.map((el, idx) => ({ todoID: el.dataset.id, position: idx })),
      };
      fetch(todoUrl('reorder/post'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
        body: JSON.stringify(payload),
      }).catch(() => {});
    } else {
      // Cross-list move
      const todoId = _globalDragging.dataset.id;
      const listType = listEl.dataset.type || 'daily';
      // data-name may be url-encoded (custom lists); decode it for the POST
      const listName = listEl.dataset.name ? decodeURIComponent(listEl.dataset.name) : '';
      const listDate = listEl.dataset.date || '';

      // Append to target list (before blank slots)
      const firstBlank = listEl.querySelector('todo-item.todo-item--blank');
      if (firstBlank) firstBlank.before(_globalDragging);
      else listEl.appendChild(_globalDragging);

      // POST to move endpoint using field names the route expects
      const form = document.createElement('form');
      const params = { new_list_type: listType, new_list_name: listName, new_due: listDate };
      Object.entries(params).forEach(([k, v]) => {
        if (v) {
          const i = document.createElement('input');
          i.name = k;
          i.value = v;
          form.appendChild(i);
        }
      });
      const fd = new FormData(form);
      fetch(todoUrl('move/post', todoId), {
        method: 'POST',
        body: fd,
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
        redirect: 'follow',
      }).catch(() => {});
    }
  });
}


/* =========================================================================
   8. Date navigation: date-picker auto-submit
   ========================================================================= */

/**
 * Auto-submit the date picker form when the user selects a date, so they
 * don't need to press a separate Go button.
 */
function initDatePicker() {
  const input = document.getElementById('date-picker');
  if (!input) return;

  input.addEventListener('change', () => {
    const form = document.getElementById('date-picker-form');
    if (!form) return;

    const dateStr = input.value;
    if (!dateStr) return;

    // Navigate to the correct dated URL
    const newUrl = `/${USERNAME}/todo/index/${dateStr}`;
    window.location.href = newUrl;
  });
}


/* =========================================================================
   9. Click-to-toggle: single click on a todo item toggles completion
   ========================================================================= */

/**
 * Single click anywhere on a todo-item (except links, buttons, inputs, and
 * the details panel) toggles completion via the hidden checkbox.
 * Optimistically flips the completed class for instant visual feedback.
 */
function initClickToToggle() {
  document.addEventListener('click', (e) => {
    // Ignore clicks on interactive elements and links
    if (e.target.tagName === 'A' || e.target.closest('a')) return;
    if (e.target.tagName === 'BUTTON' || e.target.closest('button')) return;
    if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return;
    if (e.target.closest('details')) return;

    const item = e.target.closest('todo-item[data-id]');
    if (!item) return;

    // Don't toggle while the title is in edit mode
    const title = item.querySelector('.todo-item__title');
    if (title && title.contentEditable === 'true') return;

    const checkbox = item.querySelector('.todo-item__checkbox');
    if (!checkbox) return;

    // Optimistic UI: flip completed class immediately
    checkbox.checked = !checkbox.checked;
    item.classList.toggle('todo-item--completed', checkbox.checked);

    checkbox.dispatchEvent(new Event('change', { bubbles: true }));
  });
}


/* =========================================================================
   10. Checkbox toggle: auto-submit on change
   ========================================================================= */

/**
 * Submit the toggle form when a completion checkbox changes state.
 * Uses event delegation so it works for dynamically-added items.
 * Hides the no-JS toggle buttons since the checkbox handles interaction.
 */
function initCheckboxToggle() {
  document.querySelectorAll('.todo-item__toggle-btn').forEach((btn) => {
    btn.hidden = true;
  });

  document.addEventListener('change', (e) => {
    if (!e.target.matches('todo-item input[type="checkbox"]')) return;
    const item = e.target.closest('todo-item');
    const form = e.target.closest('form');
    const toggleBtn = form && form.querySelector('.todo-item__toggle-btn');
    if (!item || !toggleBtn) return;

    const done = e.target.checked;
    item.classList.toggle('todo-item--completed', done);

    fetch(toggleBtn.getAttribute('formaction'), {
      method: 'POST',
      body: new FormData(form),
      headers: { 'X-Requested-With': 'XMLHttpRequest' },
    })
      .then((r) => {
        if (!r.ok) throw r;
        // Let the strike-through register, then settle the item into place
        setTimeout(() => sortCompleted(item), SORT_DELAY);
      })
      .catch(() => {
        e.target.checked = !done;
        item.classList.toggle('todo-item--completed', !done);
      });
  });
}

const SORT_DELAY = 700; // ms

/**
 * Move a just-toggled item: completed items go to the end of the list (above
 * the blank "add" rows); reopened ones go back above the first completed one.
 *
 * @param {HTMLElement} item
 */
function sortCompleted(item) {
  const list = item.closest('todo-list');
  if (!list) return;
  const done = item.classList.contains('todo-item--completed');
  const others = [...list.querySelectorAll('todo-item[data-id]')].filter((el) => el !== item);
  if (done) {
    const last = others[others.length - 1];
    if (last) last.after(item);
  } else {
    const firstDone = others.find((el) => el.classList.contains('todo-item--completed'));
    if (firstDone) firstDone.before(item);
    else if (others.length) others[others.length - 1].after(item);
  }
}

/**
 * Delete, Save notes and the other buttons inside a todo item post without
 * leaving the page; the list is then re-rendered from the server.
 */
function initItemForms() {
  document.addEventListener('submit', (e) => {
    const form = e.target;
    const listEl = form.closest('todo-list');
    if (!listEl || form.classList.contains('todo-new')) return;
    e.preventDefault();
    const submitter = e.submitter;
    const action = (submitter && submitter.getAttribute('formaction')) || form.action;
    const body = new FormData(form, submitter || undefined);
    fetch(action, { method: 'POST', body, headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then((r) => { if (!r.ok) throw r; return refreshList(listEl); })
      .catch(() => form.submit());
  });
}


/* =========================================================================
   11. Detail panel: close when clicking outside
   ========================================================================= */

/**
 * Close any open <details class="todo-item__details"> when a click lands
 * outside of it, so only one panel is open at a time.
 */
function initDetailPanels() {
  document.addEventListener('click', (e) => {
    document.querySelectorAll('details.todo-item__details[open]').forEach((det) => {
      if (!det.contains(e.target)) {
        det.open = false;
      }
    });
  });
}


/* =========================================================================
   12. Initialisation
   ========================================================================= */

/**
 * Boot all enhancements once the DOM is ready.
 * Each init function is wrapped so a failure in one doesn't break others.
 */
function init() {
  const fns = [
    initInlineEditing,
    initNewTodoForms,
    restoreNewTodoFocus,
    initAutoGrow,
    initDragDrop,
    initDatePicker,
    initClickToToggle,
    initCheckboxToggle,
    initItemForms,
    initDetailPanels,
  ];

  fns.forEach((fn) => {
    try {
      fn();
    } catch (err) {
      console.warn(`[todo.js] ${fn.name} failed:`, err);
    }
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
