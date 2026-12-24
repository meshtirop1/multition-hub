/* The company's own pages. They all work without this file. */
(() => {
  // A long list of contents would push the text off a small screen, so it starts closed there.
  const contents = document.querySelector('.mt-web-contents details');
  if (contents && window.matchMedia('(max-width: 999px)').matches) contents.open = false;
})();
