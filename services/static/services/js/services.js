/* Adds milestone rows to the quote form. Without this file the form keeps the empty rows it was drawn with. */
(() => {
  document.querySelectorAll('[data-milestones]').forEach((form) => {
    const rows = form.querySelector('[data-rows]');
    const empty = form.querySelector('[data-empty-row]');
    const total = form.querySelector('[name="milestones-TOTAL_FORMS"]');
    const button = form.querySelector('[data-add-row]');
    if (!rows || !empty || !total || !button) return;
    button.hidden = false;
    button.addEventListener('click', () => {
      const holder = document.createElement('template');
      holder.innerHTML = empty.innerHTML.replaceAll('__prefix__', total.value);
      total.value = String(Number(total.value) + 1);
      rows.append(holder.content);
      rows.lastElementChild.querySelector('input:not([type="hidden"])')?.focus();
    });
  });
})();
