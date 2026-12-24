/*
 * Workspace App JavaScript (workspace/static/workspace/js/workspace.js)
 * Loaded on internal Company Operations routes (projects, tasks, docs, finance, HR, directory, audit log).
 */

document.addEventListener('DOMContentLoaded', () => {
  // Optional instant client-side table filter via data-table-filter="#table-id"
  document.querySelectorAll('[data-table-filter]').forEach((input) => {
    const selector = input.getAttribute('data-table-filter');
    const table = selector ? document.querySelector(selector) : null;
    if (!table) return;
    const rows = Array.from(table.querySelectorAll('tbody tr'));
    input.addEventListener('input', () => {
      const needle = (input.value || '').trim().toLowerCase();
      rows.forEach((row) => {
        const text = (row.textContent || '').toLowerCase();
        row.classList.toggle('ws-filter-hidden', Boolean(needle) && !text.includes(needle));
      });
    });
  });

  // Confirmation prompt hook for sensitive operational actions via data-confirm
  document.querySelectorAll('body[data-app="workspace"] [data-confirm]').forEach((el) => {
    el.addEventListener('click', (event) => {
      const msg = el.getAttribute('data-confirm') || 'Are you sure you want to continue?';
      if (!window.confirm(msg)) {
        event.preventDefault();
      }
    });
  });
});
