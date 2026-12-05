/**
 * JTTBH – base.js
 * ================
 * Minimal, vanilla JS loaded on every page.
 *
 * Features
 * --------
 * - showMessage(): add a flash message from feature JS.
 * - Form helpers (get form data including hidden fields).
 *
 * Flash messages fade out with a CSS animation (base.css), not JS.
 *
 * Progressive enhancement only: all functionality is additive.
 * The page works fully without JS.
 */

'use strict';

/* ------------------------------------------------------------------ */
/* Flash message insert helper                                         */
/* ------------------------------------------------------------------ */

/**
 * Insert a flash message into <flash-messages>, creating it if absent.
 *
 * @param {string} text     – Message text to display.
 * @param {string} category – 'success' | 'error' | 'warning' | 'message'
 */
function showMessage(text, category) {
  category = category || 'message';

  var container = document.querySelector('flash-messages');

  if (!container) {
    container = document.createElement('flash-messages');
    container.setAttribute('aria-live', 'polite');
    container.setAttribute('aria-label', 'Notifications');

    // Insert before <main>, or fall back to body prepend
    var main = document.querySelector('main');
    if (main && main.parentNode) {
      main.parentNode.insertBefore(container, main);
    } else {
      document.body.insertBefore(container, document.body.firstChild);
    }
  }

  var el = document.createElement('p');
  el.dataset.kind = category;
  el.setAttribute('role', 'alert');
  el.textContent = text;

  container.appendChild(el);
}

// Expose globally so feature JS can call showMessage(...)
window.showMessage = showMessage;


/* ------------------------------------------------------------------ */
/* Form helpers                                                        */
/* ------------------------------------------------------------------ */

/**
 * Collect all name/value pairs from a <form> element, including hidden
 * fields, as a plain object.  Does NOT include file inputs.
 *
 * @param {HTMLFormElement} form
 * @returns {Object}
 */
function getFormData(form) {
  var data = {};
  var elements = form.elements;
  for (var i = 0; i < elements.length; i++) {
    var el = elements[i];
    if (!el.name || el.disabled) continue;
    if (el.type === 'checkbox' || el.type === 'radio') {
      if (el.checked) data[el.name] = el.value;
      continue;
    }
    if (el.type === 'file') continue;
    data[el.name] = el.value;
  }
  return data;
}

/**
 * Build a FormData object from a plain key-value object.
 *
 * @param {Object} data
 * @returns {FormData}
 */
function buildFormData(data) {
  var fd = new FormData();
  Object.keys(data).forEach(function (key) {
    fd.append(key, data[key]);
  });
  return fd;
}

// Expose helpers globally for feature JS
window.jttbh = window.jttbh || {};
window.jttbh.getFormData  = getFormData;
window.jttbh.buildFormData = buildFormData;
window.jttbh.showMessage  = showMessage;
