/*
 * Loaded on every page of the annotation app. The screens for labelling and checking bring their own modules.
 *
 * package.json in this folder tells "node --check" that the other files are modules. Browsers do not read it.
 */
(() => {
  const form = document.querySelector('[data-annotate]');
  if (form) import(`./${form.dataset.annotate}.js`).then((screen) => screen.start(form));
})();
