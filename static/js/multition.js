/*
 * Multition Health Tech - Shared Core JS (loaded across all Django apps).
 * App-specific interactive scripts live in <app>/static/<app>/js/<app>.js.
 */
document.addEventListener('DOMContentLoaded', () => {
  const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  // Sticky header elevation on scroll
  const siteHeader = document.querySelector('[data-site-header]') || document.querySelector('.site-header');
  if (siteHeader) {
    const syncHeaderScroll = () => {
      siteHeader.classList.toggle('is-scrolled', window.scrollY > 10);
    };
    syncHeaderScroll();
    window.addEventListener('scroll', syncHeaderScroll, { passive: true });
  }

  // Live Nairobi East Africa Time (EAT) indicator in footer
  const nairobiTimeEl = document.querySelector('[data-nairobi-time]');
  if (nairobiTimeEl) {
    const updateNairobiClock = () => {
      try {
        const formatted = new Intl.DateTimeFormat('en-GB', {
          timeZone: 'Africa/Nairobi',
          hour: '2-digit',
          minute: '2-digit',
          hour12: false,
        }).format(new Date());
        nairobiTimeEl.textContent = `${formatted} EAT`;
      } catch (_err) {
        nairobiTimeEl.textContent = '';
      }
    };
    updateNairobiClock();
    setInterval(updateNairobiClock, 30000);
  }

  // Progressive scroll-reveal choreography & metric count-up
  const revealNodes = document.querySelectorAll('[data-reveal]');
  if (revealNodes.length && !prefersReducedMotion && 'IntersectionObserver' in window) {
    document.documentElement.classList.add('js-anim-ready');

    const parentCounts = new Map();
    revealNodes.forEach((el) => {
      const parent = el.parentElement;
      const idx = parentCounts.get(parent) || 0;
      parentCounts.set(parent, idx + 1);
      el.style.setProperty('--reveal-delay', `${Math.min(idx * 65, 260)}ms`);
    });

    const animateCountUp = (el) => {
      if (el.dataset.counted === 'true') return;
      const raw = (el.textContent || '').trim();
      const target = parseInt(raw, 10);
      if (Number.isNaN(target) || target <= 0) return;
      el.dataset.counted = 'true';
      const duration = 680;
      const startTime = performance.now();
      const tick = (now) => {
        const progress = Math.min(1, (now - startTime) / duration);
        const eased = 1 - Math.pow(1 - progress, 3);
        el.textContent = String(Math.max(1, Math.round(target * eased)));
        if (progress < 1) {
          requestAnimationFrame(tick);
        } else {
          el.textContent = String(target);
        }
      };
      requestAnimationFrame(tick);
    };

    const revealObserver = new IntersectionObserver(
      (entries, obs) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          entry.target.classList.add('is-visible');
          entry.target.querySelectorAll('[data-count-up]').forEach(animateCountUp);
          obs.unobserve(entry.target);
        });
      },
      { threshold: 0.12, rootMargin: '0px 0px -30px 0px' }
    );

    revealNodes.forEach((el) => revealObserver.observe(el));
  }

  // Primary navigation: dropdown groups (details/summary) and mobile drawer
  const navToggle = document.querySelector('[data-nav-toggle]');
  const navMenu = document.querySelector('[data-nav-menu]');
  const navGroups = Array.from(document.querySelectorAll('[data-nav-group]'));
  const desktopNav = window.matchMedia('(min-width: 1081px)');

  navGroups.forEach((group) => {
    group.addEventListener('toggle', () => {
      if (group.open && desktopNav.matches) {
        navGroups.forEach((other) => { if (other !== group) other.open = false; });
      }
    });
  });
  document.addEventListener('click', (event) => {
    if (!desktopNav.matches) return;
    navGroups.forEach((group) => { if (group.open && !group.contains(event.target)) group.open = false; });
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    navGroups.forEach((group) => {
      if (group.open) {
        group.open = false;
        group.querySelector('summary')?.focus();
      }
    });
    if (navMenu && navMenu.classList.contains('is-open')) closeMobileNav();
  });

  const closeMobileNav = () => {
    navToggle?.setAttribute('aria-expanded', 'false');
    navMenu?.classList.remove('is-open');
  };
  if (navToggle && navMenu) {
    navToggle.addEventListener('click', () => {
      const expanded = navToggle.getAttribute('aria-expanded') === 'true';
      if (expanded) {
        closeMobileNav();
      } else {
        navToggle.setAttribute('aria-expanded', 'true');
        navMenu.classList.add('is-open');
      }
    });
    desktopNav.addEventListener('change', (mq) => { if (mq.matches) closeMobileNav(); });
  }

  // Workspace sidebar toggle on small screens
  const wsToggle = document.querySelector('[data-ws-toggle]');
  const wsSidebar = document.querySelector('[data-ws-sidebar]');
  if (wsToggle && wsSidebar) {
    const showMenu = (open) => {
      wsToggle.setAttribute('aria-expanded', String(open));
      wsSidebar.classList.toggle('is-open', open);
    };
    const isOpen = () => wsSidebar.classList.contains('is-open');
    const closeMenu = () => {
      showMenu(false);
      wsToggle.focus();
    };
    const wsClose = wsSidebar.querySelector('[data-ws-close]');
    wsToggle.addEventListener('click', () => {
      showMenu(!isOpen());
      if (isOpen() && wsClose) wsClose.focus();
    });
    if (wsClose) wsClose.addEventListener('click', closeMenu);
    document.addEventListener('keydown', (event) => { if (event.key === 'Escape' && isOpen()) closeMenu(); });
    document.addEventListener('click', (event) => {
      if (isOpen() && !wsSidebar.contains(event.target) && !wsToggle.contains(event.target)) closeMenu();
    });
  }

  // Answers of the labelling screen that were not sent yet stay in this tab only until somebody signs out.
  document.addEventListener('submit', (event) => {
    if (!event.target.action || !new URL(event.target.action).pathname.endsWith('/logout/')) return;
    try {
      Object.keys(sessionStorage)
        .filter((name) => name.startsWith('mlt-draft:'))
        .forEach((name) => sessionStorage.removeItem(name));
    } catch (_err) { /* Storage is switched off, so nothing is there. */ }
  });

  // Dismissible flash alerts
  document.querySelectorAll('[data-dismiss-alert]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const alert = btn.closest('.alert');
      if (alert) alert.remove();
    });
  });


  // Smooth back-to-top action in Huinno footer (.huinno-totop)
  const toTopLink = document.querySelector('.huinno-totop');
  if (toTopLink) {
    toTopLink.addEventListener('click', (event) => {
      event.preventDefault();
      window.scrollTo({
        top: 0,
        behavior: prefersReducedMotion ? 'auto' : 'smooth',
      });
    });
  }
});
