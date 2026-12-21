/*
 * Prevents double submits (double click / double tap / Enter spam) on every
 * POST form. The server also enforces idempotency with a one-time key; this
 * script gives instant UI feedback and prevents a second HTTP POST.
 */
(function () {
  'use strict';

  function lockForm(form) {
    // Disable on the next tick so the clicked button's name/value is still
    // serialized into the submitted form data (Django views rely on button names).
    setTimeout(function () {
      var buttons = form.querySelectorAll('button[type="submit"], input[type="submit"], button:not([type])');
      buttons.forEach(function (btn) {
        btn.disabled = true;
        btn.setAttribute('aria-busy', 'true');
        btn.style.opacity = '0.65';
        btn.style.pointerEvents = 'none';
      });
    }, 0);
  }

  function unlockForm(form) {
    delete form.dataset.submitting;
    form.querySelectorAll('[aria-busy="true"]').forEach(function (btn) {
      btn.disabled = false;
      btn.removeAttribute('aria-busy');
      btn.style.opacity = '';
      btn.style.pointerEvents = '';
    });
  }

  document.addEventListener('submit', function (event) {
    var form = event.target;
    if (!form || !form.method || form.method.toLowerCase() !== 'post') {
      return;
    }
    if (form.dataset.submitting === '1') {
      event.preventDefault();
      return;
    }
    if (event.defaultPrevented) {
      return;
    }
    form.dataset.submitting = '1';
    lockForm(form);
  });

  // Back/forward cache restores the page with disabled buttons: reset them.
  window.addEventListener('pageshow', function () {
    document.querySelectorAll('form[data-submitting="1"]').forEach(unlockForm);
  });
})();
