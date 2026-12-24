/* Menus and notices of the public page frame. Every page works without this file. */
(() => {
  const menuButton = document.querySelector('[data-menu-button]');
  const popups = Array.from(document.querySelectorAll('details[data-popup]'));

  const setMenu = (open) => {
    menuButton.setAttribute('aria-expanded', String(open));
    menuButton.getAttribute('aria-controls').split(' ').forEach((id) => {
      document.getElementById(id)?.classList.toggle('is-open', open);
    });
  };
  const menuIsOpen = () => menuButton?.getAttribute('aria-expanded') === 'true';

  menuButton?.addEventListener('click', () => setMenu(!menuIsOpen()));

  // Escape closes the innermost open thing and puts the keyboard focus back on its button.
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    const popup = popups.find((item) => item.open);
    if (popup) {
      popup.open = false;
      popup.querySelector('summary').focus();
    } else if (menuIsOpen()) {
      setMenu(false);
      menuButton.focus();
    }
  });

  const closeOthers = (event) => {
    popups.forEach((popup) => { if (popup.open && !popup.contains(event.target)) popup.open = false; });
  };
  document.addEventListener('click', closeOthers);
  document.addEventListener('focusin', closeOthers);

  document.querySelectorAll('[data-dismiss-alert]').forEach((button) => {
    button.addEventListener('click', () => button.closest('.alert')?.remove());
  });
})();
