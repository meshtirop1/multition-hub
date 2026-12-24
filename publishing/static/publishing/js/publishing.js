/* Multition Academic Publishing interactive helpers (copy citation, upload loading state, live search polish). */
(function () {
  'use strict';

  document.addEventListener('DOMContentLoaded', function () {
    // Loading state indicator on manuscript upload / PDF generation forms
    document.querySelectorAll('form[data-pub-loading-form]').forEach(function (form) {
      form.addEventListener('submit', function (e) {
        var btn = (e.submitter && e.submitter.hasAttribute('data-loading-label'))
          ? e.submitter
          : (!e.submitter ? form.querySelector('button[type="submit"][data-loading-label]') : null);
        if (btn) {
          btn.dataset.originalLabel = btn.textContent;
          btn.textContent = btn.getAttribute('data-loading-label') || 'Processing...';
          btn.classList.add('pub-is-loading');
        }
      });
    });

    // Copy citation text button on published article detail pages
    document.querySelectorAll('[data-copy-citation]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var targetId = btn.getAttribute('data-copy-citation');
        var el = targetId ? document.getElementById(targetId) : null;
        if (!el || !navigator.clipboard) return;
        navigator.clipboard.writeText(el.textContent.trim()).then(function () {
          var prev = btn.textContent;
          btn.textContent = 'Citation Copied';
          setTimeout(function () {
            btn.textContent = prev;
          }, 1800);
        });
      });
    });

    // Dynamic file size & extension feedback before upload
    document.querySelectorAll('input[type="file"][data-manuscript-input]').forEach(function (input) {
      input.addEventListener('change', function () {
        var statusEl = document.querySelector('[data-file-feedback]');
        if (!statusEl || !input.files || !input.files.length) return;
        var file = input.files[0];
        var sizeMb = (file.size / (1024 * 1024)).toFixed(2);
        var ext = file.name.split('.').pop().toLowerCase();
        if (ext === 'docx') {
          statusEl.textContent = 'Selected ' + file.name + ' (' + sizeMb + ' MB) - Full DOCX automated formatting & DPI inspection enabled.';
        } else if (ext === 'pdf') {
          statusEl.textContent = 'Selected ' + file.name + ' (' + sizeMb + ' MB) - PDF inspection supported (DOCX recommended for full style checks).';
        } else {
          statusEl.textContent = 'Unsupported extension .' + ext + '. Please upload a .docx or .pdf manuscript.';
        }
      });
    });
  });
})();
