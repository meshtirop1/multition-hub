/*
 * Research App JavaScript (research/static/research/js/research.js)
 * Loaded on Public Papers Library, Calls & Submissions, Internal Research Institute, and Partner Portal.
 */

document.addEventListener('DOMContentLoaded', () => {
  // Enhance BibTeX / citation <pre> blocks with a one-click Copy button (zero <div> tags used)
  document.querySelectorAll('body[data-app="research"] pre').forEach((pre) => {
    const text = (pre.textContent || '').trim();
    if (!text.startsWith('@')) return;
    if (pre.dataset.copyEnhanced === 'true') return;
    pre.dataset.copyEnhanced = 'true';

    const toolbar = document.createElement('p');
    toolbar.className = 'paper-cite-toolbar';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn btn-outline btn-sm paper-cite-copy-btn';
    btn.textContent = 'Copy BibTeX';
    btn.addEventListener('click', async () => {
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
          btn.textContent = 'Copied BibTeX';
          setTimeout(() => {
            btn.textContent = 'Copy BibTeX';
          }, 1800);
        }
      } catch (_err) {
        btn.textContent = 'Select & Copy';
      }
    });
    toolbar.appendChild(btn);
    pre.insertAdjacentElement('beforebegin', toolbar);
  });

  // Generic data-copy-text button support for DOIs, run IDs, and SHA-256 checksums
  document.querySelectorAll('body[data-app="research"] [data-copy-text]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const value = btn.getAttribute('data-copy-text') || '';
      if (!value || !navigator.clipboard) return;
      try {
        await navigator.clipboard.writeText(value);
        const orig = btn.textContent;
        btn.textContent = 'Copied';
        setTimeout(() => {
          btn.textContent = orig;
        }, 1500);
      } catch (_err) {
        // Fallback silently if clipboard permission is blocked
      }
    });
  });
});
