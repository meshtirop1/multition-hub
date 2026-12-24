/*
 * Deployments App JavaScript (deployments/static/deployments/js/deployments.js)
 * Loaded on Model Licensing & OEMs, Live Inference Sandbox, and Deployment Billing/Invoices.
 */

document.addEventListener('DOMContentLoaded', () => {
  // Auto-format JSON textareas on blur in the Live Inference Sandbox
  document.querySelectorAll('body[data-app="deployments"] textarea').forEach((area) => {
    area.addEventListener('blur', () => {
      const raw = (area.value || '').trim();
      if (!raw || (!raw.startsWith('{') && !raw.startsWith('['))) return;
      try {
        const parsed = JSON.parse(raw);
        area.value = JSON.stringify(parsed, null, 2);
      } catch (_err) {
        // Leave user input untouched if not valid JSON yet
      }
    });
  });

  // Print invoice button support via [data-print-invoice]
  document.querySelectorAll('body[data-app="deployments"] [data-print-invoice]').forEach((btn) => {
    btn.addEventListener('click', () => window.print());
  });
});
