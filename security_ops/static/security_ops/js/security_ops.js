/*
 * Security Ops App JavaScript (security_ops/static/security_ops/js/security_ops.js)
 * Loaded on Security Center (SOC), Vulnerability Scanner, Data Recovery Vault, and WAF & IP Defense.
 */

document.addEventListener('DOMContentLoaded', () => {
  // Confirmation guard for destructive or high-impact SOC actions
  document.querySelectorAll('body[data-app="security_ops"] [data-confirm]').forEach((el) => {
    el.addEventListener('click', (event) => {
      const msg = el.getAttribute('data-confirm') || 'Confirm this security action?';
      if (!window.confirm(msg)) {
        event.preventDefault();
      }
    });
  });

  // One-click copy for SHA-256 vault checksums and incident IDs via [data-copy-hash]
  document.querySelectorAll('body[data-app="security_ops"] [data-copy-hash]').forEach((el) => {
    el.addEventListener('click', async () => {
      const value = el.getAttribute('data-copy-hash') || (el.textContent || '').trim();
      if (!value || !navigator.clipboard) return;
      try {
        await navigator.clipboard.writeText(value);
        el.setAttribute('data-copied', 'true');
        setTimeout(() => el.removeAttribute('data-copied'), 1500);
      } catch (_err) {
        // Ignore clipboard errors in restricted contexts
      }
    });
  });
});
