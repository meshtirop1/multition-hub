/* ==========================================================================
   Multition Internship Management System (IMS) Client Interactions
   Per-app JS loaded automatically on all /internships/ routes.
   ========================================================================== */

(function () {
  'use strict';

  // 1. View switchers (Task Board / List / Calendar)
  document.querySelectorAll('[data-ims-view-group]').forEach(function (group) {
    var groupName = group.getAttribute('data-ims-view-group');
    var buttons = group.querySelectorAll('[data-ims-view-btn]');
    buttons.forEach(function (btn) {
      btn.addEventListener('click', function () {
        var target = btn.getAttribute('data-ims-view-btn');
        buttons.forEach(function (b) {
          b.classList.toggle('is-active', b === btn);
        });
        document.querySelectorAll('[data-ims-view-panel^="' + groupName + ':"]').forEach(function (panel) {
          var isMatch = panel.getAttribute('data-ims-view-panel') === groupName + ':' + target;
          panel.classList.toggle('is-hidden', !isMatch);
        });
      });
    });
  });

  // 2. Upload file validation & size feedback for Application and Work Submission forms
  document.querySelectorAll('input[type="file"][data-ims-upload]').forEach(function (input) {
    input.addEventListener('change', function () {
      var feedbackId = input.getAttribute('data-ims-feedback');
      var target = feedbackId ? document.getElementById(feedbackId) : null;
      if (!target) return;
      var files = Array.from(input.files || []);
      if (!files.length) {
        target.textContent = 'No file selected.';
        return;
      }
      var totalBytes = files.reduce(function (acc, f) { return acc + (f.size || 0); }, 0);
      var mb = (totalBytes / (1024 * 1024)).toFixed(2);
      var names = files.map(function (f) { return f.name; }).join(', ');
      if (totalBytes > 25 * 1024 * 1024) {
        target.textContent = 'Warning: Selected files (' + mb + ' MB) exceed the 25 MB limit.';
      } else {
        target.textContent = 'Ready to upload (' + files.length + ' file(s), ' + mb + ' MB): ' + names;
      }
    });
  });

  // 3. Submit button loading label indicator for upload forms
  document.querySelectorAll('form[data-ims-upload-form]').forEach(function (form) {
    form.addEventListener('submit', function () {
      var btn = form.querySelector('button[type="submit"][data-loading-text]');
      if (btn) {
        btn.setAttribute('data-original-text', btn.textContent);
        btn.textContent = btn.getAttribute('data-loading-text');
      }
    });
  });
})();
